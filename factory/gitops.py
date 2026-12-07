"""Merging the default branch into a ticket branch. A merge, never a rebase: the push stays a fast-forward."""
from __future__ import annotations

from pathlib import Path

from .util import current_branch, git, is_dirty, merge_in_progress, run

CLEAN, CONFLICTS, ERROR = 0, 1, 2


class MergeError(Exception):
    pass


def fetch(repo: Path, *refs: str) -> None:
    git(repo, "fetch", "-q", "--prune", "origin", *refs, timeout=180)


def conflicting_files(repo: Path, default_branch: str) -> list[str]:
    """Files that would conflict when origin/<default> is merged into HEAD (no working-tree change). Needs git ≥ 2.38."""
    r = run(["git", "-C", str(repo), "merge-tree", "--write-tree", "--name-only", f"origin/{default_branch}", "HEAD"],
            check=False)
    if r.returncode == 0:
        return []
    if r.returncode != 1:
        raise MergeError(f"git merge-tree failed: {r.stderr.strip()[:200]}")
    lines = r.stdout.splitlines()[1:]          # line 1 = tree id; then files until the first empty line
    files = []
    for line in lines:
        if not line.strip():
            break
        files.append(line.strip())
    return files


def behind(repo: Path, default_branch: str) -> int:
    return int(git(repo, "rev-list", "--count", f"HEAD..origin/{default_branch}"))


def start_merge(repo: Path, default_branch: str) -> tuple[int, list[str]]:
    """Merge origin/<default> into HEAD. (CLEAN, []) committed; (CONFLICTS, files) left in the tree for resolving."""
    branch = current_branch(repo)
    if branch in (default_branch, "HEAD"):
        raise MergeError(f"not on a ticket branch ({branch})")
    if is_dirty(repo):
        raise MergeError(f"uncommitted work in {repo}")
    if merge_in_progress(repo):
        raise MergeError("a merge is already in progress")
    fetch(repo, default_branch)
    r = run(["git", "-C", str(repo), "merge", "--no-ff", "--no-edit", "-m",
             f"Merge origin/{default_branch} into {branch}", f"origin/{default_branch}"], check=False)
    if r.returncode == 0:
        return CLEAN, []
    files = git(repo, "diff", "--name-only", "--diff-filter=U").splitlines()
    if not files:
        abort_merge(repo)
        raise MergeError(f"merge failed without conflicts: {r.stderr.strip()[:200]}")
    return CONFLICTS, files


def abort_merge(repo: Path) -> None:
    if merge_in_progress(repo):
        git(repo, "merge", "--abort")


def main(argv: list[str]) -> int:
    """factory git merge-default <repo> [--abort] [--check]"""
    from . import workspace
    from .config import load
    if not argv:
        print("usage: factory git merge-default <repo> [--abort | --check]")
        return ERROR
    repo = Path(argv[0]).resolve()
    cfg = load()
    co = workspace.from_path(cfg, repo)
    default = cfg.repo(co.repo_name).default_branch if co else "main"
    try:
        if "--abort" in argv:
            abort_merge(repo)
            print(f"merge aborted, back at {git(repo, 'rev-parse', '--short', 'HEAD')}")
            return CLEAN
        if "--check" in argv:
            fetch(repo, default)
            files = conflicting_files(repo, default)
            print("\n".join(files) or f"no conflicts with origin/{default}")
            return CONFLICTS if files else CLEAN
        code, files = start_merge(repo, default)
    except MergeError as e:
        print(f"merge-default: {e}")
        return ERROR
    if code == CLEAN:
        print(f"merged origin/{default} without conflicts: {git(repo, 'rev-parse', '--short', 'HEAD')}")
    else:
        print("\n".join(files))
    return code
