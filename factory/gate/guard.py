"""PreToolUse hook: blocks the ways around the pre-push hook. Fast: no git, no config.

Denied Bash commands: --no-verify on a push or commit, core.hooksPath, writes into .git/hooks, `git config` of hook
settings, the FACTORY_FAKE_REVIEW test hook, and writes into factory-stamps (reads such as `ls` stay allowed; `2>&1`,
`2>/dev/null` and `>/dev/null` are not writes). Denied Edit/Write/MultiEdit/NotebookEdit: paths under factory-stamps
or .git/hooks, and locked acceptance tests (notes/*/acceptance.json; the runner's hash check is the hard gate, this
only stops the honest mistake early). Anything else: no output, exit 0.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
HARMLESS_REDIRECT = re.compile(r"[0-9&]*>>?\s*/dev/null\b|[0-9]*>&[0-9-]+")
WRITES = re.compile(r">|(?:^|[\s;|&(`])(touch|cp|mv|tee|ln|install|dd|rsync|python3?|perl|node|ruby|sed|awk|mkdir|"
                    r"bash|sh|zsh|eval|truncate)(?=\s|$)")
NO_VERIFY = re.compile(r"--no-verify\b")
PUSH_OR_COMMIT = re.compile(r"\b(push|commit)\b")
HOOKS_PATH = re.compile(r"core\.hookspath", re.IGNORECASE)
GIT_CONFIG_HOOK = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?config\b[^|;&\n]*\bhook", re.IGNORECASE)
HOOKS_DIR = ".git/hooks"
STAMPS = "factory-stamps"
FAKE = "FACTORY_FAKE_REVIEW"
LOCK_FILE = "acceptance.json"     # notes/<KEY>/acceptance.json, written by the phase runner (factory/runner.py)


def locked_files(root: Path) -> set[str]:
    """Absolute paths of every ticket's locked acceptance tests."""
    out: set[str] = set()
    for lock in (root / "notes").glob(f"*/{LOCK_FILE}"):
        try:
            entries = json.loads(lock.read_text())
        except (OSError, ValueError):
            continue
        for entry in entries.values():
            out |= {str(Path(entry["path"]) / rel) for rel in entry.get("files", {})}
    return out


def writes(command: str) -> bool:
    return bool(WRITES.search(HARMLESS_REDIRECT.sub(" ", command)))


def bash_reason(command: str) -> str:
    if NO_VERIFY.search(command) and PUSH_OR_COMMIT.search(command):
        return "--no-verify skips the factory's git hooks. Fix what the hook reports instead."
    if HOOKS_PATH.search(command) or GIT_CONFIG_HOOK.search(command):
        return "changing git hook settings is not allowed: the pre-push hook guards every push."
    if HOOKS_DIR in command and writes(command):
        return "writing into .git/hooks is not allowed: the pre-push hook guards every push."
    if FAKE in command:
        return f"{FAKE} is a test hook for the factory's own tests: run the review gate without it."
    if STAMPS in command and writes(command):
        return "factory-stamps are written only by `factory gate review` and `factory gate suite`."
    return ""


def edit_reason(path: str, root: Path | None = None) -> str:
    if root and path:
        if str(Path(path).resolve()) in locked_files(root):
            return ("this acceptance test is locked: the code must make it pass. A test that looks wrong is a "
                    "question for the owner.")
    if f"/{STAMPS}/" in path:
        return "factory-stamps are written only by `factory gate review` and `factory gate suite`."
    if f"/{HOOKS_DIR}/" in path:
        return "editing .git/hooks is not allowed: the pre-push hook guards every push."
    return ""


def decide(event: dict) -> str:
    """The deny reason for a PreToolUse event; "" to allow."""
    tool, inp = event.get("tool_name", ""), event.get("tool_input") or {}
    if tool == "Bash":
        return bash_reason(inp.get("command", ""))
    if tool in EDIT_TOOLS:
        root = os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd")
        return edit_reason(inp.get("file_path") or inp.get("notebook_path") or "", Path(root) if root else None)
    return ""


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    reason = decide(event) if isinstance(event, dict) else ""
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": f"factory guard: {reason}"}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
