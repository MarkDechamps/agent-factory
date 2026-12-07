"""Test helpers: a temp factory root with config, a bare origin and ticket clones. No network."""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from factory.config import Config, parse
from factory.host.base import Pipeline, PullRequest, Thread


def sh(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_root(repos: tuple[str, ...] = ("api",), **babysitter) -> tuple[Config, Path]:
    root = Path(tempfile.mkdtemp(prefix="factory-test-"))
    origins = root / "origins"
    for name in repos:
        seed = root / "seed" / name
        seed.mkdir(parents=True)
        sh("git", "init", "-q", "-b", "main", cwd=seed)
        sh("git", "config", "user.email", "me@example.com", cwd=seed)
        sh("git", "config", "user.name", "Me", cwd=seed)
        (seed / "app.txt").write_text("one\ntwo\nthree\n")
        sh("git", "add", ".", cwd=seed)
        sh("git", "commit", "-qm", "init", cwd=seed)
        sh("git", "clone", "-q", "--bare", str(seed), str(origins / f"{name}.git"))
    raw = {
        "owner": {"name": "Me", "display_names": ["Me Myself"], "email": "me@example.com"},
        "tracker": {"type": "github", "repo": "me/api", "key_prefix": "GH"},
        "host": {"type": "github", "bots": ["review-bot"]},
        "repos": [{"name": n, "clone_url": str(origins / f"{n}.git"), "default_branch": "main", "suite": "true"}
                  for n in repos],
        "babysitter": {"notify": "", **babysitter},
    }
    return parse(raw, root), root


def clone_ticket(cfg: Config, key: str, repo: str, branch: str = "") -> Path:
    path = cfg.tickets_dir / f"{key}-thing" / repo
    path.parent.mkdir(parents=True, exist_ok=True)
    sh("git", "clone", "-q", cfg.repo(repo).clone_url, str(path))
    sh("git", "config", "user.email", "me@example.com", cwd=path)
    sh("git", "config", "user.name", "Me", cwd=path)
    if branch:
        sh("git", "switch", "-qc", branch, cwd=path)
    return path


def commit(path: Path, name: str, text: str, msg: str = "change") -> str:
    (path / name).write_text(text)
    sh("git", "add", ".", cwd=path)
    sh("git", "commit", "-qm", msg, cwd=path)
    return sh("git", "rev-parse", "HEAD", cwd=path)


class FakeHost:
    def __init__(self):
        self.prs: dict[str, PullRequest] = {}
        self.thread_list: list[Thread] = []
        self.ci: Pipeline | None = None
        self.calls: list[str] = []

    def repo_slug(self, origin_url: str) -> str:
        return "me/" + Path(origin_url).stem

    def pr_for_branch(self, slug, branch):
        return self.prs.get(branch)

    def threads(self, slug, pr):
        return list(self.thread_list)

    def reply(self, slug, pr, thread, body):
        self.calls.append(f"reply {thread.id}")

    def resolve(self, slug, pr, thread):
        self.calls.append(f"resolve {thread.id}")

    def comment(self, slug, pr, body, path="", line=0):
        self.calls.append(f"comment {path}:{line}")

    def pipeline(self, slug, branch):
        return self.ci

    def pipeline_logs(self, slug, pipeline):
        return {"build": "error: it broke\n"}

    def rerun(self, slug, pipeline):
        return "rerun"

    def check(self, slug):
        return "me"


class FakeTracker:
    def __init__(self):
        self.status_map = {}
        self.comments: list[tuple[str, str]] = []

    def statuses(self, keys):
        return {k: v for k, v in self.status_map.items() if k in keys}

    def comment(self, key, markdown):
        self.comments.append((key, markdown))
        return f"https://tracker/{key}#c1"


def pr(branch: str, state: str = "OPEN", approved: bool = False, pid: int = 7, source_sha: str = "",
       target_sha: str = "") -> PullRequest:
    return PullRequest(pid, state, f"https://host/pr/{pid}", branch, "main", source_sha, target_sha, "", approved, "Me Myself")
