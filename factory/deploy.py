"""Prod deploy facts for repos with `deployed` set: the head that should be live and the sha prod runs. Used by the
babysitter (is the new head live?). No LLM.

Contract of a repo's `deployed` command: print the commit sha prod runs (the first word of stdout counts, 7+ hex
chars, full or short); exit != 0 when prod is unreachable or unhealthy. It runs with the repo's prelude and env.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import Repo
from .util import run

CHECK_TIMEOUT = 30
_SHA = re.compile(r"^[0-9a-f]{7,40}$")


def head(repo: Repo) -> str:
    """Current sha of the repo's prod ref on origin, "" when the ref does not exist."""
    out = run(["git", "ls-remote", repo.clone_url, f"refs/heads/{repo.prod_ref}"], timeout=60).stdout.split()
    return out[0] if out else ""


def prod_sha(repo: Repo) -> tuple[bool, str]:
    """(True, sha) when the command printed a sha; else (False, why: the first stderr line or what was wrong)."""
    try:
        r = run(["bash", "-c", repo.shell(repo.deployed)], check=False, timeout=CHECK_TIMEOUT, env=repo.environ())
    except subprocess.TimeoutExpired:
        return False, f"timed out after {CHECK_TIMEOUT}s"
    if r.returncode != 0:
        first = next((line.strip() for line in r.stderr.splitlines() if line.strip()), "")
        return False, f"exit {r.returncode}" + (f": {first[:200]}" if first else "")
    words = r.stdout.split()
    sha = words[0].lower() if words else ""
    if not _SHA.match(sha):
        return False, f"printed {sha[:40]!r}, not a commit sha" if sha else "printed nothing"
    return True, sha


def matches(a: str, b: str) -> bool:
    """Same commit: one is a prefix of the other, at least 7 chars."""
    a, b = a.lower(), b.lower()
    return min(len(a), len(b)) >= 7 and (a.startswith(b) or b.startswith(a))

