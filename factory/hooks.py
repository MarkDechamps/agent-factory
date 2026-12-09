"""Claude Code hooks of the factory session (wired in .claude/settings.json). Each reads the hook JSON on stdin.

session-start  → not set up: tell Claude to run first start. Else: start the babysitter, show what needs the owner.
activity       → PostToolUse: touch notes/<KEY>/.active for each ticket checkout the tool call touched, so the
                 babysitter leaves a ticket alone while a session works on it. The mark holds the session id, so
                 `ticket close` can tell its own mark from another session's.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

from . import inbox, workspace
from .config import ROOT, ConfigError, load


def _out(context: str, event: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}))


def session_start(data: dict) -> int:
    if data.get("source") not in (None, "startup", "resume"):
        return 0
    try:
        cfg = load()
    except ConfigError as e:
        _out(f"AGENT FACTORY NOT SET UP ({e}). Before any other work, do 'First start' in {ROOT}/CLAUDE.md.",
             "SessionStart")
        return 0
    from .babysitter.daemon import ensure
    started = ensure(cfg)
    items = inbox.open_items(cfg)
    important = [i for i in items if i.level == inbox.IMPORTANT]
    lines = [f"Babysitter {'started' if started else 'running'}. Inbox: {len(important)} important, "
             f"{len(items) - len(important)} info (`factory inbox`)."]
    for i in important:
        lines.append(f"- [{i.id}] {i.key + ': ' if i.key else ''}{i.text}" + (f" → {i.action}" if i.action else ""))
    from . import calls
    lines.append("Project tools (run one instead of doing its work by hand; name them in every worker brief):\n"
                 + calls.table(cfg))
    if important:
        lines.append("Handle the important items with the user first (unless the user starts a ticket task: then one "
                     "line at the end of the report). Done → `factory inbox done <id>`.")
    _out("\n".join(lines), "SessionStart")
    return 0


PATH_KEYS = ("file_path", "path", "notebook_path", "command", "pattern")


def activity(data: dict) -> int:
    try:
        cfg = load()
    except ConfigError:
        return 0
    tickets = str(cfg.tickets_dir)
    inp = data.get("tool_input") or {}
    texts = [str(inp.get(k, "")) for k in PATH_KEYS] + [str(data.get("cwd", ""))]
    keys = set()
    for text in texts:
        for m in re.finditer(re.escape(tickets) + r"/([^/\s'\"]+)", text):
            co = workspace.from_path(cfg, Path(tickets) / m.group(1) / "x")
            if co:
                keys.add(co.key)
    from . import calls
    calls.record(cfg, data, keys)
    now, session = time.time(), str(data.get("session_id", ""))
    for key in keys:
        with workspace.ticket_lock(cfg, key):         # never recreate notes/<KEY> while it is being archived
            active = workspace.notes(cfg, key) / ".active"
            if active.exists() and now - active.stat().st_mtime < 60 and active.read_text() == session:
                continue
            active.write_text(session)
    return 0


def main(argv: list[str]) -> int:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    handler = {"session-start": session_start, "activity": activity}.get(argv[0] if argv else "")
    if not handler:
        print("usage: factory hook session-start | activity", file=sys.stderr)
        return 2
    return handler(data)
