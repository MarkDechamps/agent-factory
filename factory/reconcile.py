"""Drift check between the tracker, the code host state the babysitter saw, and what is on disk. No LLM, no network
unless --live. The babysitter runs it once a day and files what it finds as info items.

factory reconcile [--live] [--fix]
  --live  ask the tracker for current statuses (else the babysitter's last sync)
  --fix   repair what is safe to repair: reinstall missing or stale pre-push hooks, settle inbox items of tickets
          whose checkout is gone. Never deletes a checkout or changes a branch.
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass

from . import inbox, workspace
from .config import ROOT, Config, load
from .util import current_branch, git, git_ok, git_path, is_dirty, read_json

STALE_DIRTY_DAYS = 3


@dataclass(frozen=True)
class Finding:
    key: str
    text: str
    fixable: bool = False


def _hook_ok(co: workspace.Checkout) -> bool:
    hook = git_path(co.path, "hooks/pre-push")
    return hook.exists() and f"PYTHONPATH={ROOT}" in hook.read_text().replace("'", "")


def _ticket_findings(cfg: Config, key: str, live: dict) -> list[Finding]:
    out: list[Finding] = []
    t = live.get(key) or read_json(workspace.ticket_state_file(cfg, key), {})
    cos = workspace.checkouts(cfg, key)
    states = [read_json(workspace.state_file(cfg, key, c.repo_name), {}) for c in cos]
    category, status = t.get("category", ""), t.get("status", "")
    if category in ("done", "dropped") and cos:
        open_work = [c.repo_name for c in cos if is_dirty(c.path)]
        out.append(Finding(key, f"{key} is '{status}' in the tracker but its checkout is still here"
                                + (f" (uncommitted work in {', '.join(open_work)})" if open_work else "")
                                + f": close it with `factory ticket close {key}`"))
    merged = [s for s in states if s.get("pr_state") == "MERGED"]
    if merged and len(merged) == len([s for s in states if s.get("pr")]) and category not in ("done", "dropped", ""):
        out.append(Finding(key, f"{key}: every PR is merged but the tracker still says '{status}'"))
    if category and not t.get("assignee_is_me") and t.get("assignee") and cos:
        out.append(Finding(key, f"{key} is assigned to {t['assignee']} in the tracker, but you have a checkout of it"))
    if t and not cos and any(i.key == key for i in inbox.open_items(cfg)):
        out.append(Finding(key, f"{key}: inbox items remain but the checkout is gone", fixable=True))
    for c in cos:
        out += _checkout_findings(cfg, c)
    return out


def _checkout_findings(cfg: Config, co: workspace.Checkout) -> list[Finding]:
    out: list[Finding] = []
    where = f"{co.key}/{co.repo_name}"
    if not _hook_ok(co):
        out.append(Finding(co.key, f"{where}: pre-push hook missing or pointing at an old factory path", fixable=True))
    if not git_ok(co.path, "rev-parse", "--verify", "-q", "HEAD"):
        return out + [Finding(co.key, f"{where}: the clone has no commits (broken checkout?)")]
    repo = cfg.repo(co.repo_name)
    branch = current_branch(co.path)
    last = int(git(co.path, "log", "-1", "--format=%ct") or 0)
    if is_dirty(co.path) and time.time() - last > STALE_DIRTY_DAYS * 86400:
        out.append(Finding(co.key, f"{where}: uncommitted changes and no commit for {STALE_DIRTY_DAYS}+ days"))
    if branch == repo.default_branch and (workspace.notes_path(cfg, co.key) / "progress.md").exists():
        out.append(Finding(co.key, f"{where}: work has progress notes but the clone is still on {branch}"))
    for spec in repo.copy_files:
        name = spec.partition(":")[2] or spec.rsplit("/", 1)[-1]
        if not (co.path / name).exists():
            out.append(Finding(co.key, f"{where}: copied file {name} is missing (from copy_files)"))
    return out


def _orphans(cfg: Config) -> list[Finding]:
    out = []
    if cfg.tickets_dir.is_dir():
        known = {c.ticket_dir for c in workspace.checkouts(cfg)}
        for d in sorted(cfg.tickets_dir.iterdir()):
            if d.is_dir() and d not in known:
                out.append(Finding("", f"{d} holds no ticket clone (empty, or a name the tracker key pattern does not match)"))
    for key in sorted({i.key for i in inbox.open_items(cfg) if i.key}):
        if not workspace.ticket_dir(cfg, key) and not workspace.notes_path(cfg, key).exists():   # archived counts
            out.append(Finding(key, f"{key}: inbox items for a ticket with neither checkout nor notes", fixable=True))
    return out


def findings(cfg: Config, live: bool = False) -> list[Finding]:
    statuses: dict = {}
    keys = workspace.ticket_keys(cfg)
    if live and keys:
        from .tracker import make
        statuses = {k: {"status": s.status, "category": s.category, "assignee": s.assignee,
                        "assignee_is_me": s.assignee_is_me} for k, s in make(cfg).statuses(keys).items()}
    out: list[Finding] = []
    for key in keys:
        out += _ticket_findings(cfg, key, statuses)
    from . import calls
    return out + _orphans(cfg) + [Finding("", text) for text in calls.findings(cfg)]


def fix(cfg: Config, found: list[Finding]) -> list[str]:
    from .gate.prepush import install_hook
    done = []
    for co in workspace.checkouts(cfg):
        if not _hook_ok(co):
            install_hook(co.path, cfg.repo(co.repo_name).default_branch, cfg.repo(co.repo_name).push_default)
            done.append(f"reinstalled the pre-push hook in {co.key}/{co.repo_name}")
    gone = {f.key for f in found if f.fixable and "inbox items" in f.text}
    for item in inbox.open_items(cfg):
        if item.key in gone and inbox.done(cfg, item.id):
            done.append(f"settled inbox item {item.id} of {item.key}")
    return done


def main(argv: list[str]) -> int:
    cfg = load()
    found = findings(cfg, live="--live" in argv)
    if "--fix" in argv:
        for line in fix(cfg, found):
            print(f"fixed: {line}")
        found = findings(cfg, live=False)
    for f in found:
        print(f"{'(fixable) ' if f.fixable else ''}{f.text}")
    if not found:
        print("reconcile: no drift")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
