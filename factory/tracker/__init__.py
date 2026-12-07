from __future__ import annotations

from ..config import Config
from .base import Comment, Status, Ticket, Tracker


def make(cfg: Config) -> Tracker:
    if cfg.tracker.type == "jira":
        from .jira import JiraTracker
        return JiraTracker(cfg)
    from .github import GitHubTracker
    return GitHubTracker(cfg)


__all__ = ["make", "Ticket", "Status", "Comment", "Tracker"]
