from __future__ import annotations

from ..config import Config
from .base import CodeHost, Pipeline, PullRequest, Thread, ThreadComment


def make(cfg: Config) -> CodeHost:
    if cfg.host.type == "bitbucket":
        from .bitbucket import BitbucketHost
        return BitbucketHost(cfg)
    from .github import GitHubHost
    return GitHubHost(cfg)


__all__ = ["make", "CodeHost", "Pipeline", "PullRequest", "Thread", "ThreadComment"]
