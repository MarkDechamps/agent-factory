"""Prod deploy facts for repos with `deployed` set: the head that should be live, the sha prod runs, and where the CI
config deploys from. Used by the babysitter (is the new head live?) and setup.py (is the check right?). No LLM.

Contract of a repo's `deployed` command: print the commit sha prod runs (the first word of stdout counts, 7+ hex
chars, full or short); exit != 0 when prod is unreachable or unhealthy. It runs with the repo's prelude and env.
"""
from __future__ import annotations

import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import Repo
from .util import run

HINT = "see docs/DESIGN.md, Prod check: a command that prints the sha prod runs, secrets in files you make"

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


# ---------- CI config discovery (setup)

@dataclass(frozen=True)
class DeployJob:
    file: str             # repo-relative CI config path
    branch: str           # trigger branch, "" when the config does not say plainly


_GH_PUSH = re.compile(r"push:\s*\n\s+branches:\s*(\[[^\]]*\]|(?:\n\s*-\s*\S+)+)")
_BRANCH_RX = (
    re.compile(r"\$CI_COMMIT_BRANCH\s*==\s*[\"']([^\"']+)"),               # GitLab rules
    re.compile(r"only:\s*\n\s*-\s*['\"]?([\w./-]+)"),                       # GitLab only:
    re.compile(r"branches:\s*\n\s+['\"]?([\w./*-]+)['\"]?\s*:"),            # Bitbucket branches:
    re.compile(r"\bbranch\s*\(?\s*['\"]([^'\"]+)"),                          # Jenkins when { branch 'main' }
)


def _ci_files(src: Path) -> list[Path]:
    wf = src / ".github" / "workflows"
    files = sorted(wf.glob("*.y*ml")) if wf.is_dir() else []
    return files + [p for p in (src / "bitbucket-pipelines.yml", src / ".gitlab-ci.yml", src / "Jenkinsfile")
                    if p.is_file()]


def _branch(text: str) -> str:
    m = _GH_PUSH.search(text)
    if m:
        items = re.findall(r"[\w.*][\w./*-]*", m.group(1))
        return items[0] if items else ""
    for rx in _BRANCH_RX:
        m = rx.search(text)
        if m:
            return m.group(1)
    return ""


def find_jobs(src: Path) -> list[DeployJob]:
    """CI configs in a checkout that mention a deploy, with the branch that triggers them when it is plain."""
    out = []
    for p in _ci_files(src):
        text = p.read_text(errors="replace")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("#", "//")))
        if re.search(r"deploy", code, re.IGNORECASE):
            out.append(DeployJob(str(p.relative_to(src)), _branch(code)))
    return out


# ---------- setup.py checks

def _clone(repo: Repo, into: Path, *how: str) -> Path:
    run(["git", "clone", "-q", *how, "--single-branch", "--branch", repo.prod_ref, repo.clone_url, str(into)],
        timeout=300)
    return into


def known(repo: Repo, sha: str) -> bool:
    """Does origin's prod ref have this commit (full or short sha)? Blobless clone: history only."""
    with tempfile.TemporaryDirectory() as tmp:
        dest = _clone(repo, Path(tmp) / "r", "--bare", "--filter=blob:none")
        return run(["git", "-C", str(dest), "rev-parse", "-q", "--verify", f"{sha}^{{commit}}"],
                   check=False).returncode == 0


def setup_lines(repo: Repo) -> list[tuple[str, str, str]]:
    """setup.py's (level, what, hint) lines for the repo's prod check."""
    what = f"{repo.name}: prod check"
    if repo.deployed:
        ok, out = prod_sha(repo)
        if not ok:
            return [("WARN", what, f"`deployed` failed ({out}): the babysitter can't confirm prod; {HINT}")]
        tip = head(repo)
        if matches(out, tip):
            return [("OK", f"{what}: prod runs {out[:8]}, the head of {repo.prod_ref}", "")]
        if known(repo, out):
            return [("OK", f"{what}: prod runs {out[:8]} of {repo.prod_ref} (head {tip[:8]}: deploy pending)", "")]
        return [("WARN", what, f"`deployed` printed {out[:12]}, which {repo.prod_ref} on origin does not have: "
                               f"it reads the wrong value, or set deploy_ref; {HINT}")]
    with tempfile.TemporaryDirectory() as tmp:
        jobs = find_jobs(_clone(repo, Path(tmp) / "r", "--depth", "1"))
    if not jobs:
        return [("OK", f"{what}: no auto-deploy found, prod check off", "")]
    out = []
    for j in jobs:
        ref = f"; set deploy_ref = \"{j.branch}\"" if j.branch and j.branch != repo.prod_ref else ""
        out.append(("WARN", f"{repo.name}: deploys on push to {j.branch or 'a branch'} ({j.file}) but no `deployed` "
                            f"check: the babysitter can't confirm prod", f"set deployed in [[repos]] {repo.name}{ref}; {HINT}"))
    return out
