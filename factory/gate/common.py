"""Shared by the gate modules: which checkout and repo config a path is, ticket key, stamps."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from .. import workspace
from ..config import Config, ConfigError, Repo
from ..util import current_branch, git_common_dir, run, write_atomic

STAMPS = "factory-stamps"
REVIEW, SUITE = "review", "suite"


class GateError(Exception):
    """A usage or state error; `code` is the exit code."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def log(prog: str, message: str) -> None:
    print(f"{prog}: {message}", file=sys.stderr)


def toplevel(path: str | Path) -> Path:
    r = run(["git", "-C", str(path), "rev-parse", "--show-toplevel"], check=False)
    if r.returncode != 0:
        raise GateError(f"not a git repo: {path}")
    return Path(r.stdout.strip())


def locate(cfg: Config, path: str | Path) -> tuple[Path, Repo]:
    """Toplevel of the checkout and its [[repos]] config (by the tickets/<KEY>/<repo> layout, else the dir name)."""
    top = toplevel(path)
    checkout = workspace.from_path(cfg, top)
    try:
        return top, cfg.repo(checkout.repo_name if checkout else top.name)
    except ConfigError as e:
        raise GateError(str(e)) from None


def ticket_key(cfg: Config, top: Path, key: str | None) -> str:
    """--key, else the key of the tickets/ dir, else the first key in the branch name."""
    if key:
        return workspace.normalize_key(key)
    checkout = workspace.from_path(cfg, top)
    if checkout:
        return checkout.key
    m = workspace.key_regex(cfg).search(current_branch(top))
    if not m:
        raise GateError(f"no ticket key in the path or branch of {top}: pass --key")
    return workspace.normalize_key(m.group(0))


def stamp_path(repo: Path, kind: str, sha: str) -> Path:
    return git_common_dir(repo) / STAMPS / kind / sha


def has_stamp(repo: Path, kind: str, sha: str) -> bool:
    return stamp_path(repo, kind, sha).is_file()


def write_stamp(repo: Path, kind: str, sha: str, note: str) -> None:
    write_atomic(stamp_path(repo, kind, sha), f"{time.strftime('%Y-%m-%d %H:%M')} {note}\n")


def remove_stamp(repo: Path, kind: str, sha: str) -> None:
    stamp_path(repo, kind, sha).unlink(missing_ok=True)
