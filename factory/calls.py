"""Bash calls of every Claude run in the factory, and what they say about work worth a script. No LLM.

The PostToolUse hook (`factory hook activity`) records each Bash call of sessions, subagents and headless workers in
.factory/calls.jsonl. A call is tied to a ticket by FACTORY_KEY (headless runs), a ticket path in the command, or the
one ticket its session touched.

factory tools table                          the project tools, as prompts and briefs inline them
factory tools candidates [--key K] [--json]  commands and command sequences repeated across tickets: script material
factory tools usage                          per tool: runs, work done by hand that it replaces, tickets since added

Project tools live in project/tools/ and are listed in project/TOOLS.md, one table row each:
  | `name` | what it does | usage | `regex` |
The regex (on the normalized command, see `normalize`) says which by-hand work the tool replaces.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from . import workspace
from .config import Config
from .util import append_jsonl, read_jsonl

MAX_ARG = 2000
MIN_TICKETS, MIN_COUNT, LIMIT = 2, 3, 10
UNUSED_AFTER_TICKETS = 10
# Reading, routine git and the factory's own CLI are no script material. Matched on the normalized command.
IGNORE = re.compile(r"^(ls|cat|head|tail|less|grep|rg|find|wc|echo|pwd|tree|file|stat|sed -n|awk|sort|which|"
                    r"git (status|log|diff|show|branch|rev-parse|add|commit|fetch|remote|stash list)|"
                    r"<factory>/bin/factory|bin/factory|\./bin/factory|sleep|true|cd)\b")
ROW = re.compile(r"^\|\s*`([^`]+)`\s*\|([^|]*)\|([^|]*)\|\s*`?([^|`]*)`?\s*\|\s*$")


@dataclass(frozen=True)
class Call:
    ts: float
    session: str
    key: str
    job: str
    command: str


@dataclass(frozen=True)
class Tool:
    name: str
    what: str
    usage: str
    replaces: str          # regex on the normalized command, "" when none


def path(cfg: Config) -> Path:
    return cfg.state_dir / "calls.jsonl"


# ---------- recording (from the PostToolUse hook)

def record(cfg: Config, data: dict, keys: set[str]) -> None:
    if data.get("tool_name") != "Bash":
        return
    command = str((data.get("tool_input") or {}).get("command", ""))
    if not command:
        return
    key = os.environ.get("FACTORY_KEY") or (next(iter(keys)) if len(keys) == 1 else "")
    append_jsonl(path(cfg), {"ts": time.time(), "session": data.get("session_id", ""), "key": key,
                             "job": os.environ.get("FACTORY_JOB", "session"), "command": command[:MAX_ARG]})


def load(cfg: Config) -> list[Call]:
    """Every recorded call; a call without a key gets the key of its session when that session touched one ticket."""
    raw = read_jsonl(path(cfg))
    keys_of: dict[str, set[str]] = defaultdict(set)
    for r in raw:
        if r.get("key"):
            keys_of[r.get("session", "")].add(r["key"])
    out = []
    for r in raw:
        key = r.get("key") or ""
        session_keys = keys_of.get(r.get("session", ""), set())
        if not key and len(session_keys) == 1:
            key = next(iter(session_keys))
        out.append(Call(r["ts"], r.get("session", ""), key, r.get("job", ""), r["command"]))
    return out


# ---------- normalizing

def normalize(cfg: Config, command: str) -> str:
    """The command with what changes per ticket replaced: paths, keys, shas, numbers, quoted text, heredoc bodies."""
    s = command.split("<<", 1)[0] + (" <<heredoc" if "<<" in command else "")
    s = re.sub(re.escape(str(cfg.tickets_dir)) + r"/[^/\s]+/([^/\s]+)", r"<repo:\1>", s)
    s = re.sub(re.escape(str(cfg.notes_dir)) + r"/[^/\s]+", "<notes>", s)
    s = s.replace(str(cfg.root), "<factory>").replace(str(Path.home()), "~")
    s = workspace.key_regex(cfg).sub("<KEY>", s)
    s = re.sub(r"\b[0-9a-f]{7,40}\b", "<sha>", s)
    s = re.sub(r"\b\d{3,}\b", "<n>", s)
    s = re.sub(r"'[^']*'|\"[^\"]*\"", "<s>", s)
    s = re.sub(r"\bgit -C \S+", "git", s)
    s = re.sub(r"^\s*cd \S+\s*&&\s*", "", s)
    return " ".join(s.split())


def _build_tools(cfg: Config) -> re.Pattern | None:
    """The repos' test, suite and format commands: running them is expected, not script material."""
    heads = {" ".join(c.split()[:1]) for r in cfg.repos for c in (r.test, r.suite, r.format_check) if c.strip()}
    return re.compile(r"^(" + "|".join(re.escape(h) for h in sorted(heads)) + r")\b") if heads else None


def _ignored(cfg: Config, normalized: str, build: re.Pattern | None) -> bool:
    return bool(IGNORE.match(normalized) or (build and build.match(normalized)) or "project/tools/" in normalized)


# ---------- project tools

def tools(cfg: Config) -> list[Tool]:
    f = cfg.root / "project" / "TOOLS.md"
    if not f.exists():
        return []
    out = []
    for line in f.read_text().splitlines():
        m = ROW.match(line.strip())
        if m and m.group(1).strip() not in ("Script",):
            out.append(Tool(m.group(1).strip(), m.group(2).strip(), m.group(3).strip(), m.group(4).strip()))
    return out


def table(cfg: Config) -> str:
    """One line per project tool, for prompts and briefs."""
    rows = [f"- project/tools/{t.name}: {t.what}" + (f" (usage: {t.usage.strip('`')})" if t.usage else "")
            for t in tools(cfg)]
    return "\n".join(rows) or "(none yet)"


def _replaces(t: Tool) -> re.Pattern | None:
    try:
        return re.compile(t.replaces) if t.replaces else None
    except re.error:
        return None


# ---------- candidates

def candidates(cfg: Config, key: str | None = None, min_tickets: int = MIN_TICKETS, min_count: int = MIN_COUNT,
               limit: int = LIMIT) -> list[dict]:
    """Commands and sequences of 2-3 commands that recur on several tickets and no tool replaces yet."""
    build = _build_tools(cfg)
    covered = [p for p in map(_replaces, tools(cfg)) if p]
    runs: dict[str, list[tuple[str, Call]]] = defaultdict(list)
    for c in load(cfg):
        if not c.key:
            continue
        n = normalize(cfg, c.command)
        if not _ignored(cfg, n, build) and not any(p.search(n) for p in covered):
            runs[c.session].append((n, c))
    seen: dict[tuple[str, ...], dict] = {}
    for calls in runs.values():
        for size in (1, 2, 3):
            for i in range(len(calls) - size + 1):
                window = calls[i:i + size]
                pattern = tuple(n for n, _ in window)
                if size > 1 and len(set(pattern)) == 1:
                    continue                   # a command repeated in a row is the single-command candidate
                entry = seen.setdefault(pattern, {"pattern": list(pattern), "count": 0, "tickets": set(),
                                                  "example": [c.command[:300] for _, c in window]})
                entry["count"] += 1
                entry["tickets"].add(window[0][1].key)
    found = [e for e in seen.values() if len(e["tickets"]) >= min_tickets and e["count"] >= min_count
             and (key is None or key in e["tickets"])]
    found = [e for e in found if not any(_inside(e, o) for o in found)]
    found.sort(key=lambda e: (-len(e["tickets"]), -len(e["pattern"]), -e["count"]))
    return [{**e, "tickets": sorted(e["tickets"])} for e in found[:limit]]


def _inside(e: dict, other: dict) -> bool:
    """e is a shorter part of `other` that occurs on the same tickets: report only the longer one."""
    a, b = e["pattern"], other["pattern"]
    return (len(a) < len(b) and e["tickets"] == other["tickets"]
            and any(b[i:i + len(a)] == a for i in range(len(b) - len(a) + 1)))


# ---------- usage

def usage(cfg: Config) -> list[dict]:
    calls = load(cfg)
    out = []
    for t in tools(cfg):
        script = cfg.root / "project" / "tools" / t.name
        added = script.stat().st_mtime if script.exists() else 0.0
        runs = [c for c in calls if f"project/tools/{t.name}" in c.command]
        pattern = _replaces(t)
        by_hand = [c for c in calls if pattern and "project/tools/" not in c.command
                   and pattern.search(normalize(cfg, c.command)) and c.ts >= added]
        since = {c.key for c in calls if c.key and c.ts >= added}
        out.append({"tool": t.name, "exists": script.exists(), "runs": len(runs), "by_hand": len(by_hand),
                    "by_hand_examples": [f"{c.key or '-'} {c.job}: {c.command[:200]}" for c in by_hand[-3:]],
                    "tickets_since": len(since),
                    "unused": script.exists() and not runs and len(since) >= UNUSED_AFTER_TICKETS,
                    "bad_regex": bool(t.replaces) and pattern is None})
    return out


def by_hand(cfg: Config, key: str) -> list[str]:
    """Calls on this ticket that did by hand what a project tool does."""
    lines = []
    for t in tools(cfg):
        pattern = _replaces(t)
        if not pattern:
            continue
        for c in load(cfg):
            if c.key == key and "project/tools/" not in c.command and pattern.search(normalize(cfg, c.command)):
                lines.append(f"{c.job} did by hand what project/tools/{t.name} does: {c.command[:200]}")
    return lines


def findings(cfg: Config) -> list[str]:
    """For the daily reconcile."""
    out = []
    for u in usage(cfg):
        if not u["exists"]:
            out.append(f"project/TOOLS.md lists {u['tool']}, but project/tools/{u['tool']} does not exist")
        elif u["unused"]:
            out.append(f"project tool {u['tool']} ran on none of the last {u['tickets_since']} tickets: drop it and "
                       f"its TOOLS.md row, or say in the row when to use it")
        if u["bad_regex"]:
            out.append(f"project/TOOLS.md: the Replaces regex of {u['tool']} does not compile")
    return out


def candidates_text(found: list[dict]) -> str:
    if not found:
        return "(none)"
    lines = []
    for e in found:
        lines.append(f"- {e['count']}x on {len(e['tickets'])} tickets ({', '.join(e['tickets'])}): "
                     + " ; then ".join(f"`{p}`" for p in e["pattern"]))
        lines += [f"    e.g. {x}" for x in e["example"]]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    from .config import load as load_config
    cfg = load_config()
    cmd = argv[0] if argv else ""
    if cmd == "table":
        print(table(cfg))
        return 0
    if cmd == "candidates":
        key = workspace.normalize_key(argv[argv.index("--key") + 1]) if "--key" in argv else None
        found = candidates(cfg, key)
        print(json.dumps(found, indent=2) if "--json" in argv else candidates_text(found))
        if key and "--json" not in argv:
            for line in by_hand(cfg, key):
                print(f"by hand: {line}")
        return 0
    if cmd == "usage":
        rows = usage(cfg)
        if not rows:
            print("no project tools yet")
        for u in rows:
            flags = [f for f, on in (("MISSING", not u["exists"]), ("UNUSED", u["unused"]),
                                     ("BAD REGEX", u["bad_regex"])) if on]
            print(f"{u['tool']:<24} runs {u['runs']:>4}  by hand {u['by_hand']:>3}  tickets since added "
                  f"{u['tickets_since']:>3}  {' '.join(flags)}")
            for x in u["by_hand_examples"]:
                print(f"    by hand: {x}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2
