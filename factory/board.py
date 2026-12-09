"""Ticket board: per ticket who must act, the step checklist, CI and alerts. Facts only (notes, git, stamps, babysitter
state); no network, so the side pane can refresh it every few seconds for free.

factory board            text, the pane layout
factory board --json     for the pane mod
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import inbox, pause, workspace
from .config import Config, load
from .util import current_branch, git, git_common_dir, git_ok, is_locked, read_json

QUESTION, YOU, WORKING, OTHERS, APPROVED, PAUSED, IDLE = \
    "question", "you", "working", "others", "approved", "paused", "idle"
ICON = {QUESTION: "❓", YOU: "👉", WORKING: "🔄", OTHERS: "⏳", APPROVED: "✔", PAUSED: "⏸", IDLE: "·"}
MARK = {"done": "✓", "current": "▶", "open": "·", "action": "!", "skipped": "-"}
ORDER = [QUESTION, YOU, WORKING, OTHERS, APPROVED, PAUSED, IDLE]
STEP_RX = re.compile(r"^\s*-\s*\[(?P<x>[ xX])\]\s*step\s+(?P<n>[\w.]+)\s+(?P<text>.*)$", re.IGNORECASE)


@dataclass
class Step:
    num: str
    label: str
    mark: str = "open"
    sub: list["Step"] = field(default_factory=list)


@dataclass
class Card:
    key: str
    title: str
    status: str
    who: str
    group: str                    # mine | others | unassigned
    steps: list[Step]
    ci: str = ""
    alerts: list[str] = field(default_factory=list)
    resume: str = ""              # command that continues the ticket
    pause: str = pause.RUNNING    # running | requested (paused, a phase still runs) | paused


def _ticked(progress: str, word: str) -> bool:
    return bool(re.search(rf"\[[xX]\][^\n]*{word}", progress, re.IGNORECASE))


def _stamped(path: Path, kind: str) -> bool:
    try:
        sha = git(path, "rev-parse", "HEAD")
        return (git_common_dir(path) / "factory-stamps" / kind / sha).exists()
    except Exception:
        return False


def _impl_steps(progress: str) -> list[Step]:
    out = []
    for line in progress.splitlines():
        m = STEP_RX.match(line)
        if m and "suite" not in m["text"].lower():
            out.append(Step(f"4.{m['n']}", m["text"].strip(), "done" if m["x"].lower() == "x" else "open"))
    first_open = next((s for s in out if s.mark == "open"), None)
    if first_open:
        first_open.mark = "current"
    return out


def card(cfg: Config, key: str) -> Card:
    notes = workspace.notes_path(cfg, key)
    progress = (notes / "progress.md").read_text() if (notes / "progress.md").exists() else ""
    ticket = read_json(workspace.ticket_state_file(cfg, key), {})
    cos = workspace.checkouts(cfg, key)
    states = [read_json(workspace.state_file(cfg, key, c.repo_name), {}) for c in cos]
    on_branch = [c for c in cos if current_branch(c.path) != cfg.repo(c.repo_name).default_branch]
    alerts: list[str] = []

    dirty = sum(len(git(c.path, "status", "--porcelain", "--untracked-files=no").splitlines()) for c in cos)
    if dirty:
        alerts.append(f"{dirty} uncommitted")
    ahead = [c for c in on_branch if git_ok(c.path, "rev-parse", "-q", "--verify", f"origin/{current_branch(c.path)}")
             and git(c.path, "rev-list", "--count", f"origin/{current_branch(c.path)}..HEAD") != "0"]
    commits = bool(on_branch) and all(
        git(c.path, "rev-list", "--count", f"origin/{cfg.repo(c.repo_name).default_branch}..HEAD") != "0" for c in on_branch)
    pushed = commits and not ahead and all(
        git_ok(c.path, "rev-parse", "-q", "--verify", f"origin/{current_branch(c.path)}") for c in on_branch)
    prs = [s for s in states if s.get("pr")]
    merged = bool(prs) and all(s.get("pr_state") == "MERGED" for s in prs)
    posted = merged and all(s.get("merged_posted") for s in prs)
    prod = [s for c, s in zip(cos, states) if cfg.repo(c.repo_name).deployed and s.get("pr")]
    live = merged and all(s.get("deployed") for s in prod)
    approved = bool(prs) and all(s.get("approved") for s in prs if s.get("pr_state") == "OPEN")

    impl = _impl_steps(progress)
    implemented = bool(impl) and all(s.mark == "done" for s in impl) or (not impl and commits)
    checks = [
        ("1", "Setup", bool(cos)),
        ("2", "Read ticket", (notes / "ticket.md").exists()),
        ("3", "Grill + plan (approved)", _ticked(progress, "plan approved")),
        ("4", "Implement", implemented),
        ("5", "Commit", implemented and commits and not dirty),      # step commits mid-implementation don't count
        ("6", "Gate CLEAN", bool(on_branch) and all(_stamped(c.path, "review") for c in on_branch)),
        ("7", "Full suite (HEAD)", bool(on_branch) and all(_stamped(c.path, "suite") for c in on_branch)),
        ("8", "Skill retro", _ticked(progress, "retro")),
        ("9", "Push + PR notes", pushed),
        ("10", "Hand over to babysitter", bool(prs)),
        ("11", "PR merged", merged),
    ]
    if any(cfg.repo(c.repo_name).deployed for c in cos):      # the repo's prod check confirms the merge is live
        checks.append(("12", "Live on prod", live))
    checks.append((str(len(checks) + 1), "Tracker comment, close here", posted))
    you_steps = ("3", "8", "9", checks[-1][0])
    steps = [Step(n, label, "done" if ok else "open") for n, label, ok in checks]
    steps[3].sub = impl
    if prs:                                               # a PR proves the pre-PR steps; open ones were skipped
        for s in steps[:9]:
            if s.mark == "open":
                s.mark = "skipped"
    else:   # the arrow marks where the ticket is: a bookkeeping step a later step outran was skipped; gate and suite
            # stay open, they are bound to HEAD and a commit after them means they must run again
        last_done = max((i for i, s in enumerate(steps) if s.mark == "done"), default=-1)
        for s in steps[:last_done]:
            if s.mark == "open" and s.num not in ("6", "7"):
                s.mark = "skipped"
    current = next((s for s in steps if s.mark == "open"), None)
    if current:
        current.mark = "current"

    items = inbox.open_items(cfg, key)
    alerts += [("⚑ " if i.level == inbox.IMPORTANT else "· ") + i.text[:120] for i in items]
    if (notes / "plan.md").exists() and not _ticked(progress, "plan approved"):
        alerts.append("⚑ approve or change the plan")
    ci = next((s.get("ci", "") for s in states if s.get("ci")), "")

    working = (is_locked(notes / ".worker") or workspace.running_jobs(cfg, key)
               or ((notes / ".active").exists() and time.time() - (notes / ".active").stat().st_mtime < 180)
               or "RUNNING" in ci.upper() or "PENDING" in ci.upper())
    paused = pause.state(cfg, key)
    if any(i.level == inbox.IMPORTANT and i.action.startswith("answer") for i in items):   # a worker asked
        who = QUESTION
    elif paused == pause.PAUSED:
        who = PAUSED
    elif working:
        who = WORKING
    elif any(i.level == inbox.IMPORTANT for i in items) or dirty or (current and current.num in you_steps):
        who = YOU
    elif approved and not merged:
        who = APPROVED
    elif prs:
        who = OTHERS
    else:
        who = YOU if cos else IDLE
    group = "mine" if ticket.get("assignee_is_me") or not ticket.get("assignee") and cos else \
        ("unassigned" if not ticket.get("assignee") else "others")
    tdir = workspace.ticket_dir(cfg, key)
    title = tdir.name[len(key) + 1:] if tdir and len(tdir.name) > len(key) else ""
    return Card(key, title, ticket.get("status", ""), who, group, steps, ci, alerts, f"/ticket {key}", paused)


def _card_or_placeholder(cfg: Config, key: str) -> Card:
    """A checkout still being cloned has no HEAD yet: show the ticket instead of failing the whole board."""
    try:
        return card(cfg, key)
    except subprocess.CalledProcessError:
        return Card(key, "", "", YOU, "mine", [], alerts=["checkout not ready"], resume=f"/ticket {key}")


def cards(cfg: Config) -> list[Card]:
    keys = {k for k in workspace.ticket_keys(cfg) if not workspace.is_archived(cfg, k)}   # archived: work over
    out = [_card_or_placeholder(cfg, k) for k in sorted(keys)]
    return sorted(out, key=lambda c: (c.group != "mine", ORDER.index(c.who), c.key))


def render(cfg: Config, cs: list[Card]) -> str:
    lines = []
    folded: dict[str, int] = {}
    for c in cs:
        if c.group != "mine":
            folded[c.group] = folded.get(c.group, 0) + 1
            continue
        pausing = " (pausing after this phase)" if c.pause == pause.REQUESTED else ""
        lines.append(f"{ICON[c.who]} ▾ {c.key} {c.status}…{c.title}{pausing}")
        for s in c.steps:
            lines.append(f"    {MARK[s.mark]} {s.num} {s.label}")
            lines += [f"      {MARK[x.mark]} {x.num} {x.label}" for x in s.sub]
        if c.ci:
            lines.append(f"    ci {c.ci}")
        lines += [f"    {a}" for a in c.alerts]
    lines += [f"  ▸ {g.capitalize()} ({n})" for g, n in folded.items()]
    lines.append(f"updated {time.strftime('%H:%M')} · {cfg.tickets_dir.name} · "
                 + " · ".join(f"{ICON[w]} {w}" for w in (QUESTION, YOU, WORKING, OTHERS, APPROVED, PAUSED)))
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    cfg = load()
    cs = cards(cfg)
    if "--json" in argv:
        print(json.dumps({"updated": time.time(), "cards": [asdict(c) for c in cs]}, ensure_ascii=False))
    else:
        print(render(cfg, cs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
