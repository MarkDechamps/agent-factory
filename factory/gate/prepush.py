"""git pre-push hook: Claude may push only stamped commits (review CLEAN + suite green) to a ticket branch.

Installed by install_hook() as a small shell shim in each ticket clone's hooks dir; git runs it with
<remote name> <remote url> as arguments and `<local ref> <local sha> <remote ref> <remote sha>` lines on stdin.
Without CLAUDECODE=1 in the environment everything is allowed: the owner pushes from their own terminal.
Refused for Claude: deleting a remote ref, force pushes, pushes to the default branch (allowed with the repo's
`push_default = true`: projects that merge finished tickets straight into it), non-branch refs, and a local sha
without both stamps.
"""
from __future__ import annotations

import argparse
import os
import shlex
import sys
from pathlib import Path

from ..config import ROOT
from ..util import git_ok, git_path
from .common import REVIEW, SUITE, has_stamp, toplevel

FACTORY = ROOT / "bin" / "factory"
OWNER_HINT = "The owner can push by hand from their own terminal."


def _zero(sha: str) -> bool:
    return set(sha) == {"0"}


def refusal(repo: Path, default_branch: str, line: str, push_default: bool = False) -> str:
    """Why this ref update may not be pushed by Claude; "" when it may."""
    try:
        local_ref, local_sha, remote_ref, remote_sha = line.split()
    except ValueError:
        return f"unexpected pre-push input line: {line!r}"
    if _zero(local_sha):
        return f"deleting {remote_ref} on the remote is not allowed. {OWNER_HINT}"
    if not remote_ref.startswith("refs/heads/"):
        return f"only branches may be pushed, not {remote_ref}. {OWNER_HINT}"
    if remote_ref == f"refs/heads/{default_branch}" and not push_default:
        return f"pushing to the default branch {default_branch} is not allowed: push the ticket branch. {OWNER_HINT}"
    if not _zero(remote_sha) and not git_ok(repo, "merge-base", "--is-ancestor", remote_sha, local_sha):
        return (f"{remote_ref} on the remote ({remote_sha[:12]}) is not an ancestor of {local_sha[:12]}: no force "
                f"pushes. Fetch and merge origin/{remote_ref.removeprefix('refs/heads/')} instead. {OWNER_HINT}")
    return _missing_stamps(repo, local_sha)


def _missing_stamps(repo: Path, sha: str) -> str:
    if not has_stamp(repo, REVIEW, sha):
        return (f"{sha[:12]} has no CLEAN review. Run `{FACTORY} gate review {repo}` (in the background, takes "
                f"minutes), fix or answer every OPEN item, commit, rerun until it prints CLEAN, then push. "
                f"Every new commit needs the review and the suite again. {OWNER_HINT}")
    if not has_stamp(repo, SUITE, sha):
        return (f"{sha[:12]} has no green full suite. Run `{FACTORY} gate suite {repo} --detach` (or in the "
                f"background), wait until its .exit file exists and holds 0, then push. {OWNER_HINT}")
    return ""


def check(repo: Path, default_branch: str, lines: list[str], push_default: bool = False) -> list[str]:
    return [r for line in lines if line.strip() and (r := refusal(repo, default_branch, line, push_default))]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factory pre-push")
    p.add_argument("--default-branch", required=True)
    p.add_argument("--push-default", action="store_true", help="Claude may push stamped commits to the default branch")
    p.add_argument("remote", nargs="?")
    p.add_argument("url", nargs="?")
    a = p.parse_args(argv)
    lines = sys.stdin.read().splitlines()
    if os.environ.get("CLAUDECODE") != "1":
        return 0
    refusals = check(toplevel(Path.cwd()), a.default_branch, lines, a.push_default)
    for r in refusals:
        print(f"factory pre-push: refused: {r}", file=sys.stderr)
    return 1 if refusals else 0


def install_hook(repo_path: str | Path, default_branch: str, push_default: bool = False) -> Path:
    """Write the pre-push shim into the clone's hooks dir; returns its path."""
    hook = git_path(repo_path, "hooks/pre-push")
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        "# agent factory: Claude may push only reviewed, suite-green commits (factory/gate/prepush.py)\n"
        f"PYTHONPATH={shlex.quote(str(ROOT))} exec {shlex.quote(sys.executable)} -m factory.gate.prepush "
        f"--default-branch {shlex.quote(default_branch)}{' --push-default' if push_default else ''} \"$@\"\n")
    hook.chmod(0o755)
    return hook


if __name__ == "__main__":
    sys.exit(main())
