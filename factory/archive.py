"""Archived tickets: once a ticket's work is over, notes/<KEY>/ moves whole to notes/archived/<KEY>/, so notes/ holds
only active tickets. Nothing is deleted; restore moves it back. No network, no LLM.

factory notes archive <KEY>    archive by hand (refuses while a checkout holds unsaved work or a worker/job runs)
factory notes restore <KEY>    move an archived ticket back to notes/<KEY> (a no-op when it is active; merges a split)

The work is over when (a) every PR is merged, the tracker comment is posted (`merged_posted`) and, per repo with
`deployed`, the merge is live on prod; or (b) the tracker says done/dropped and no checkout is left. The babysitter
archives such a ticket each tick and `factory ticket close` just before deleting the checkout, but never while a
checkout has a dirty tree or unpushed commits, a worker, runner or job lock is held, `.active` is fresh, or inbox
items for the ticket are open. The readiness check and the move run under the ticket lock (workspace.ticket_lock),
which every writer that creates or moves notes/<KEY> takes too. Should both notes/<KEY> and notes/archived/<KEY> exist
anyway, restore and notes() merge the archive back when notes/<KEY> holds only markers (.active, *.lock); otherwise
the babysitter files one important inbox item and leaves both alone.
"""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

from . import inbox, workspace
from .config import Config, load
from .util import is_locked, read_json


def keys(cfg: Config) -> list[str]:
    """Active ticket keys: a checkout or a notes/<KEY> dir; never archived ones, never the factory's own notes."""
    found = set(workspace.ticket_keys(cfg))
    if cfg.notes_dir.is_dir():
        rx = workspace.key_regex(cfg)
        found |= {d.name for d in cfg.notes_dir.iterdir() if d.is_dir() and rx.fullmatch(d.name)}
    return sorted(k for k in found if k != workspace.FACTORY_KEY and not workspace.is_archived(cfg, k))


def work_over(cfg: Config, key: str, closing: bool = False) -> str:
    """Why the ticket's work is over, "" while it is not. `closing`: its checkout is about to be deleted (ticket
    close, after checking it holds no unsaved work), so it counts as gone."""
    notes = workspace.notes_path(cfg, key)
    states = {r.name: read_json(notes / "state" / f"{r.name}.json", {}) for r in cfg.repos}
    prs = {name: st for name, st in states.items() if st.get("pr")}
    if prs and all(st.get("pr_state") == "MERGED" and st.get("merged_posted") for st in prs.values()) and \
            all(st.get("deployed") for name, st in prs.items() if cfg.repo(name).deployed):
        return "merged, tracker comment posted" + (", live on prod" if any(cfg.repo(n).deployed for n in prs) else "")
    category = read_json(notes / "state" / "_ticket.json", {}).get("category", "")
    if category in ("done", "dropped") and (closing or not workspace.checkouts(cfg, key)):
        return f"{category} in the tracker, no checkout left"
    return ""


def blockers(cfg: Config, key: str, by_hand: bool = False) -> list[str]:
    """Why the ticket must not be archived now. By hand, the owner decides: a fresh `.active` and open inbox items
    do not block."""
    notes = workspace.notes_path(cfg, key)
    out = [why for co in workspace.checkouts(cfg, key) if (why := workspace.unsaved_work(cfg, co))]
    if is_locked(notes / ".worker"):
        out.append("a worker or the phase runner holds the ticket")
    out += [f"job {name} runs" for name in workspace.running_jobs(cfg, key)]
    if by_hand:
        return out
    active = notes / ".active"
    if active.exists() and time.time() - active.stat().st_mtime < cfg.babysitter.idle_minutes * 60:
        out.append("a session worked on it recently")
    if inbox.open_items(cfg, key):
        out.append("inbox items are open")
    return out


def ready(cfg: Config, key: str, closing: bool = False) -> str:
    """Why the ticket can be archived now, "" when it cannot."""
    if key == workspace.FACTORY_KEY or workspace.is_archived(cfg, key) or not (cfg.notes_dir / key).is_dir():
        return ""
    why = work_over(cfg, key, closing)
    return why if why and not blockers(cfg, key) else ""


def archive(cfg: Config, key: str) -> Path:
    src, dest = cfg.notes_dir / key, workspace.archived_dir(cfg) / key
    if key == workspace.FACTORY_KEY:
        raise PermissionError("the factory's own notes are never archived")
    with workspace.ticket_lock(cfg, key):
        if not src.is_dir():
            raise FileNotFoundError(f"no notes/{key} to archive" + (" (archived already)" if dest.is_dir() else ""))
        if dest.exists():
            raise FileExistsError(split_text(key))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
    return dest


def archive_if_ready(cfg: Config, key: str) -> str:
    """Archive the ticket when it is ready; the check and the move under one ticket lock. Why, "" when not."""
    with workspace.ticket_lock(cfg, key):
        why = ready(cfg, key)
        if why:
            archive(cfg, key)
        return why


def split_text(key: str) -> str:
    return (f"notes/{key} and notes/archived/{key} both exist and notes/{key} holds more than markers: compare them "
            f"by hand, keep one")


def restore(cfg: Config, key: str) -> Path | None:
    """Move notes/archived/<KEY> back; None when the ticket was not archived. A split (both dirs) is merged back when
    notes/<KEY> holds only markers, else FileExistsError."""
    with workspace.ticket_lock(cfg, key):
        if workspace.is_split(cfg, key):
            if not workspace.merge_split(cfg, key):
                raise FileExistsError(split_text(key))
            return cfg.notes_dir / key
        if not workspace.is_archived(cfg, key):
            return None
        dest = cfg.notes_dir / key
        shutil.move(str(workspace.archived_dir(cfg) / key), str(dest))
        return dest


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("archive", "restore"):
        print(__doc__.split("\n\n", 1)[1].split("\n\n", 1)[0], file=sys.stderr)
        return 2
    cfg = load()
    key = workspace.normalize_key(argv[1])
    if argv[0] == "restore":
        try:
            dest = restore(cfg, key)
        except FileExistsError as e:
            print(f"notes: {e}", file=sys.stderr)
            return 4
        print(f"restored {dest}" if dest else f"{key} is not archived" + (" (active)" if (cfg.notes_dir / key).is_dir()
                                                                         else " (no notes)"))
        return 0
    why = blockers(cfg, key, by_hand=True)
    if why:
        print(f"notes: {key} not archived: {'; '.join(why)}", file=sys.stderr)
        return 4
    try:
        print(f"archived {archive(cfg, key)}")
    except (FileNotFoundError, FileExistsError, PermissionError) as e:
        print(f"notes: {e}", file=sys.stderr)
        return 4
    return 0
