"""PR comment threads → gate items (ids PR-<root comment id>).

A thread is open when it is not resolved, its last comment is not the owner's own (a bot posting under a name in
host.bots counts as a reviewer), and the gate has not already judged it FIXED/ANSWERED since its last comment
(pr-handled.json: {"PR-<id>": <last comment id when judged>}).
"""
from __future__ import annotations

from pathlib import Path

from ..config import Config
from ..host.base import CodeHost, PullRequest, Thread, ThreadComment
from ..util import git, read_json

HANDLED = "pr-handled.json"


def item_id(thread: Thread) -> str:
    return f"PR-{thread.id}"


def open_pr(host: CodeHost, repo: Path, branch: str) -> tuple[str, PullRequest | None]:
    """(slug, open PR of the branch or None). ValueError when origin is not on this host."""
    slug = host.repo_slug(git(repo, "remote", "get-url", "origin"))
    pr = host.pr_for_branch(slug, branch)
    return slug, pr if pr and pr.state == "OPEN" else None


def _own(cfg: Config, comment: ThreadComment) -> bool:
    return comment.author in cfg.owner.display_names and comment.author not in cfg.host.bots


def is_open(cfg: Config, thread: Thread, handled: dict[str, int]) -> bool:
    if thread.resolved or not thread.comments:
        return False
    last = thread.comments[-1]
    return not _own(cfg, last) and last.id > handled.get(item_id(thread), 0)


def to_item(thread: Thread) -> dict:
    flat = (f"{c.author}: {' '.join(c.body.split())}" for c in thread.comments)
    return {
        "id": item_id(thread),
        "last": thread.comments[-1].id,
        "severity": f"pr-comment by {thread.comments[0].author}",
        "path": thread.path or "general",
        "line": thread.line,
        "text": "  ⟶  ".join(flat),
    }


def open_items(cfg: Config, threads: list[Thread], review_dir: Path) -> list[dict]:
    handled = read_json(review_dir / HANDLED, {})
    return [to_item(t) for t in threads if is_open(cfg, t, handled)]
