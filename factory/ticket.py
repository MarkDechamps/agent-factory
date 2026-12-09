"""Ticket checkouts: one fresh clone per repo under tickets/<KEY>-<slug>/<repo>.

factory ticket key '<key or url>'                 → the normalized key
factory ticket new <repo> <KEY> [slug]            → clone on the default branch, copy secret files, install the pre-push hook
factory ticket branches <repo> <KEY>              → update the default branch, list remote branches that name the key
factory ticket switch <repo> <KEY> <branch>       → switch to an existing remote branch (never creates one)
factory ticket skills <repo> <KEY>                → the checkout's skills and agents: name, path, description (no bodies)
factory ticket close <KEY>                        → delete the checkout dir; refuses with unpushed or dirty work. Archives
                                                    the notes first when the ticket's work is over (factory/archive.py)
factory ticket run <KEY> [--detach]               → after the plan is approved: run the rest unattended to ready-to-push
factory ticket pause <KEY>                        → pause after this phase: the runner stops before the next one, no new
                                                    babysitter workers or job workers (factory/pause.py)
factory ticket resume <KEY>                       → lift the pause; restarts the detached run when it stopped for it
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from . import archive, pause, repo_skills, workspace
from .config import Config, expand, load
from .util import current_branch, git, git_ok, run

EXISTS, NOT_ON_REMOTE, UNSAFE = 2, 3, 4


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


def new(cfg: Config, repo_name: str, key: str, slug: str = "") -> Path:
    repo = cfg.repo(repo_name)
    tdir = workspace.ticket_dir(cfg, key) or cfg.tickets_dir / (f"{key}-{slugify(slug)}" if slugify(slug) else key)
    target = tdir / repo_name
    if target.exists():
        raise FileExistsError(f"already exists: {target}")
    tdir.mkdir(parents=True, exist_ok=True)
    # autocrlf=input: the working tree keeps the repo's LF even with a global autocrlf=true (WSL: mvnw → /bin/sh^M)
    run(["git", "clone", "--quiet", "--config", "core.autocrlf=input", "--branch", repo.default_branch,
         repo.clone_url, str(target)], timeout=900)
    for spec in repo.copy_files:
        src, _, dest = spec.partition(":")
        src_path = Path(expand(src))
        if src_path.is_file():
            name = dest or src_path.name
            shutil.copy2(src_path, target / name)
            if not git_ok(target, "check-ignore", "-q", name):   # a secret must never be committed
                with (target / ".git" / "info" / "exclude").open("a") as f:
                    f.write(f"/{name}\n")
        else:
            print(f"warning: {src_path} not found; copy it into {target} by hand", file=sys.stderr)
    from .gate.prepush import install_hook
    install_hook(target, repo.default_branch, repo.push_default)
    archive.restore(cfg, key)          # a new checkout means the ticket is active again
    workspace.notes(cfg, key)
    return target


def _target(cfg: Config, repo_name: str, key: str) -> Path:
    tdir = workspace.ticket_dir(cfg, key)
    if not tdir or not (tdir / repo_name / ".git").exists():
        raise FileNotFoundError(f"no checkout of {repo_name} for {key}: run `factory ticket new {repo_name} {key}`")
    return tdir / repo_name


def update_default(cfg: Config, repo_name: str, path: Path) -> None:
    default = cfg.repo(repo_name).default_branch
    if current_branch(path) == default:
        git(path, "pull", "--quiet", "--ff-only", "--prune", timeout=300)
    else:
        git(path, "fetch", "--quiet", "--prune", "origin", timeout=300)


def branches(cfg: Config, repo_name: str, key: str) -> list[str]:
    path = _target(cfg, repo_name, key)
    update_default(cfg, repo_name, path)
    rx = re.compile(rf"(^|[^A-Za-z0-9]){re.escape(key)}([^0-9]|$)", re.IGNORECASE)
    remote = git(path, "branch", "-r", "--format=%(refname:lstrip=3)").splitlines()
    return [b for b in remote if rx.search(b)]


def switch(cfg: Config, repo_name: str, key: str, branch: str) -> Path:
    path = _target(cfg, repo_name, key)
    update_default(cfg, repo_name, path)
    if not git_ok(path, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"):
        raise LookupError(f"branch not on remote: {branch}")
    git(path, "switch", "--quiet", branch)
    return path


def close(cfg: Config, key: str) -> tuple[Path, str]:
    """Archive the notes when the ticket's work is over, then delete the checkout dir (a failed archive keeps the
    checkout). The closing session's own `.active` does not block that. Returns the dir and why it was archived (""
    when it was not)."""
    tdir = workspace.ticket_dir(cfg, key)
    if not tdir:
        raise FileNotFoundError(f"no checkout dir for {key}")
    for co in workspace.checkouts(cfg, key):
        why = workspace.unsaved_work(cfg, co)
        if why:
            raise PermissionError(why)
    with workspace.ticket_lock(cfg, key):
        _drop_own_mark(cfg, key)
        why = archive.ready(cfg, key, closing=True)
        if why:
            archive.archive(cfg, key)
        shutil.rmtree(tdir)
    return tdir, why


def _drop_own_mark(cfg: Config, key: str) -> None:
    """Delete `.active` when the closing session wrote it (the activity hook stores the session id; Claude Code puts
    the same id in CLAUDE_CODE_SESSION_ID). Another session's recent mark stays and blocks the archive; the babysitter
    archives once it is stale."""
    active = workspace.notes_path(cfg, key) / ".active"
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if session and active.is_file() and active.read_text().strip() == session:
        active.unlink()


def main(argv: list[str]) -> int:
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    if cmd == "run":
        from .runner import main as run
        return run(rest)
    cfg = load()
    from .tracker import make as make_tracker
    try:
        if cmd == "key" and len(rest) == 1:
            print(make_tracker(cfg).parse_key(rest[0]))
        elif cmd == "new" and len(rest) in (2, 3):
            key = make_tracker(cfg).parse_key(rest[1])
            path = new(cfg, rest[0], key, rest[2] if len(rest) == 3 else "")
            print(f"{git(path, 'log', '-1', '--oneline')}\n{path}")
        elif cmd == "branches" and len(rest) == 2:
            print("\n".join(branches(cfg, rest[0], rest[1].upper())))
        elif cmd == "switch" and len(rest) == 3:
            path = switch(cfg, rest[0], rest[1].upper(), rest[2])
            print(f"{git(path, 'log', '-1', '--oneline')}\n{path}")
        elif cmd == "skills" and len(rest) == 2:
            path = _target(cfg, rest[0], rest[1].upper())
            print(f"skills:\n{repo_skills.index(path) or '(none)'}\nagents:\n{repo_skills.agents(path) or '(none)'}")
        elif cmd == "pause" and len(rest) == 1:
            key = workspace.normalize_key(rest[0])
            if pause.pause(cfg, key) == pause.REQUESTED:
                print(f"{key}: pause requested; it pauses when the running phase ends")
            else:
                print(f"{key}: paused")
        elif cmd == "resume" and len(rest) == 1:
            key = workspace.normalize_key(rest[0])
            if pause.resume(cfg, key):
                print(f"{key}: resumed; the run continues in the background (notes/{key}/run.log)")
            else:
                print(f"{key}: resumed (nothing to restart)")
        elif cmd == "close" and len(rest) == 1:
            tdir, archived = close(cfg, rest[0].upper())
            print(f"deleted {tdir}; " + (f"notes archived ({archived})" if archived else "notes kept"))
        else:
            print(__doc__.split("\n\n", 1)[1], file=sys.stderr)
            return 1
    except ValueError as e:
        print(f"ticket: {e}", file=sys.stderr)
        return 1
    except FileExistsError as e:
        print(f"ticket: {e}", file=sys.stderr)
        return EXISTS
    except LookupError as e:
        print(f"ticket: {e}", file=sys.stderr)
        return NOT_ON_REMOTE
    except (PermissionError, FileNotFoundError) as e:
        print(f"ticket: {e}", file=sys.stderr)
        return UNSAFE
    return 0
