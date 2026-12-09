"""Paused tickets: the owner pauses a ticket "after this step" (credits running low, say) and resumes it later.

factory ticket pause <KEY>     the current phase finishes, then the phase runner stops before the next one
factory ticket resume <KEY>    clears the pause; restarts the detached run when the runner stopped for it

The pause is the marker notes/<KEY>/.paused (JSON: since, and `stopped` once the runner stopped for it), found in
the archived notes too. While it is there the runner starts no phase, the babysitter starts no worker or runner on the
ticket (it still watches), and `factory job worker` refuses the ticket.
"""
from __future__ import annotations

import time
from pathlib import Path

from . import inbox, workspace
from .config import Config
from .util import is_locked, read_json, write_json

MARKER = ".paused"
RUNNING, REQUESTED, PAUSED = "running", "requested", "paused"   # not paused / paused, a phase still runs / paused


def marker(cfg: Config, key: str) -> Path:
    return workspace.notes_path(cfg, key) / MARKER


def is_paused(cfg: Config, key: str) -> bool:
    return marker(cfg, key).is_file()


def busy(cfg: Config, key: str) -> bool:
    """A phase, a worker or a job still runs on the ticket."""
    notes = workspace.notes_path(cfg, key)
    return is_locked(notes / ".worker") or bool(workspace.running_jobs(cfg, key))


def state(cfg: Config, key: str) -> str:
    if not is_paused(cfg, key):
        return RUNNING
    return REQUESTED if busy(cfg, key) else PAUSED


def pause(cfg: Config, key: str) -> str:
    """Set the pause (kept as it is when already set); the state after it."""
    path = workspace.notes(cfg, key) / MARKER
    if not path.is_file():
        write_json(path, {"since": time.time()})
    return state(cfg, key)


def stopped(cfg: Config, key: str, where: str) -> None:
    """The runner stopped for the pause (`where`: "after <phase>"): resume restarts it."""
    path = marker(cfg, key)
    write_json(path, {**read_json(path, {}), "stopped": where})


def resume(cfg: Config, key: str) -> bool:
    """Clear the pause and its inbox items; True when the detached run was restarted (the runner had stopped for the
    pause and nothing holds the ticket now). A phase still running when the pause is lifted simply goes on."""
    path = marker(cfg, key)
    data = read_json(path, {}) if path.is_file() else {}
    path.unlink(missing_ok=True)
    for item in inbox.open_items(cfg, key):
        if item.text.startswith(f"{key} paused"):
            inbox.done(cfg, item.id)
    if not data.get("stopped") or busy(cfg, key):
        return False
    from . import runner
    runner.detach(cfg, key)
    return True
