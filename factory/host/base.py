"""Code host interface. Implementations: github.py, bitbucket.py. Repos are identified by their origin URL."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class PullRequest:
    id: int
    state: str            # OPEN | MERGED | DECLINED (closed without merge)
    url: str
    source_branch: str
    target_branch: str
    source_sha: str
    target_sha: str
    merge_sha: str        # "" while open or when unknown
    approved: bool
    author: str           # display name


@dataclass(frozen=True)
class ThreadComment:
    id: int
    author: str           # display name
    created: str          # ISO 8601
    body: str


@dataclass(frozen=True)
class Thread:
    """A review thread: a root comment plus its replies, oldest first. General PR comments are one-comment threads."""
    id: int               # root comment id (GitHub: review comment id or issue comment id)
    path: str             # repo-relative path, "" for a general comment
    line: int             # new-side line, 0 when none
    resolved: bool
    outdated: bool
    comments: tuple[ThreadComment, ...]
    can_reply: bool = True     # False for GitHub issue comments (replies become new PR comments)


@dataclass(frozen=True)
class Pipeline:
    id: str               # run id/uuid as the host names it
    number: str           # human build number
    state: str            # PENDING | RUNNING | COMPLETED
    result: str           # SUCCESSFUL | FAILED | ERROR | STOPPED | "" while running
    sha: str
    url: str


class CodeHost(Protocol):
    def repo_slug(self, origin_url: str) -> str:
        """'owner/name' or 'workspace/name' from a clone URL. ValueError when the URL is not on this host."""

    def pr_for_branch(self, slug: str, branch: str) -> PullRequest | None:
        """The open PR of the branch, else the most recent closed/merged one, else None."""

    def threads(self, slug: str, pr: int) -> list[Thread]:
        """All comment threads of the PR, every page."""

    def reply(self, slug: str, pr: int, thread: Thread, body: str) -> None: ...

    def resolve(self, slug: str, pr: int, thread: Thread) -> None:
        """Mark the thread resolved; no-op where the host has no resolve for that kind of comment."""

    def comment(self, slug: str, pr: int, body: str, path: str = "", line: int = 0) -> None:
        """New PR comment; inline at path:line (new side) when given."""

    def pipeline(self, slug: str, branch: str) -> Pipeline | None:
        """Latest CI run of the branch, None when there is none."""

    def pipeline_logs(self, slug: str, pipeline: Pipeline) -> dict[str, str]:
        """Failed step/job name → log text (tail is enough, max ~200 kB per step)."""

    def rerun(self, slug: str, pipeline: Pipeline) -> str:
        """Start the pipeline again; returns a short description."""

    def check(self, slug: str) -> str:
        """Verify login and access to the repo; returns 'who am I' text. Raises ApiError with a fix hint."""
