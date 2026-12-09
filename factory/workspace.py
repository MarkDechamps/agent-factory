"""Where tickets live: tickets/<KEY>-<slug>/<repo> checkouts, notes/<KEY>/ (active) and notes/archived/<KEY>/
(archived: the work is over; see factory/archive.py). No network."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .util import current_branch, git, git_ok, is_dirty, is_locked

ARCHIVED = "archived"     # notes/archived/<KEY>/
FACTORY_KEY = "factory"   # notes/factory/: factory work that is no ticket (jobs); never archived, never on the board


def key_regex(cfg: Config) -> re.Pattern:
    """Normalized ticket key in free text: SHOP-123 (Jira project) or GH-123 (GitHub key_prefix)."""
    prefix = cfg.tracker.project if cfg.tracker.type == "jira" else (cfg.tracker.key_prefix or "GH")
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(prefix)}-[0-9]+(?![0-9])", re.IGNORECASE)


def normalize_key(key: str) -> str:
    """A ticket key as typed → its normal form; the factory's own key stays as it is."""
    return key if key == FACTORY_KEY else key.upper()


@dataclass(frozen=True)
class Checkout:
    key: str
    repo_name: str        # the [[repos]] name
    path: Path            # the clone
    ticket_dir: Path      # tickets/<KEY>-<slug>


def ticket_dir(cfg: Config, key: str) -> Path | None:
    """The existing tickets/<KEY> or tickets/<KEY>-<slug> dir; ValueError when there are several."""
    found = [d for d in cfg.tickets_dir.glob(f"{key}*") if d.is_dir() and _dir_key(cfg, d.name) == key]
    if len(found) > 1:
        raise ValueError(f"several dirs for {key}: {', '.join(str(d) for d in found)}")
    return found[0] if found else None


def _dir_key(cfg: Config, name: str) -> str | None:
    m = key_regex(cfg).match(name)
    return normalize_key(m.group(0)) if m else None


def checkouts(cfg: Config, key: str | None = None) -> list[Checkout]:
    """Every ticket repo clone (optionally of one key), sorted by key then repo."""
    out: list[Checkout] = []
    if not cfg.tickets_dir.is_dir():
        return out
    for tdir in sorted(cfg.tickets_dir.iterdir()):
        k = _dir_key(cfg, tdir.name) if tdir.is_dir() else None
        if not k or (key and k != key):
            continue
        for repo in sorted(tdir.iterdir()):
            if (repo / ".git").exists():
                out.append(Checkout(k, repo.name, repo, tdir))
    return out


def ticket_keys(cfg: Config) -> list[str]:
    return sorted({c.key for c in checkouts(cfg)})


def archived_dir(cfg: Config) -> Path:
    return cfg.notes_dir / ARCHIVED


def is_archived(cfg: Config, key: str) -> bool:
    return not (cfg.notes_dir / key).is_dir() and (archived_dir(cfg) / key).is_dir()


def notes_path(cfg: Config, key: str) -> Path:
    """Where the notes of a key are, without creating anything: notes/<KEY>, else notes/archived/<KEY> when archived."""
    return archived_dir(cfg) / key if is_archived(cfg, key) else cfg.notes_dir / key


def notes(cfg: Config, key: str) -> Path:
    """The notes dir of a key, created when the key has none. An archived ticket's notes stay where they are (no
    second notes/<KEY> next to the archive); `factory notes restore` brings them back."""
    p = notes_path(cfg, key)
    p.mkdir(parents=True, exist_ok=True)
    return p


JOB_META = ".job.json"    # notes/<KEY>/jobs/<name>.job.json: a job's meta (factory/jobs.py)


def jobs_path(cfg: Config, key: str) -> Path:
    """The jobs dir of a key, without creating anything."""
    return notes_path(cfg, key) / "jobs"


def job_name(meta: Path) -> str:
    return meta.name.removesuffix(JOB_META)


def running_jobs(cfg: Config, key: str) -> list[str]:
    """Names of the key's jobs that run now (their lock notes/<KEY>/jobs/<name>.lock is held)."""
    d = jobs_path(cfg, key)
    return sorted(job_name(m) for m in d.glob(f"*{JOB_META}") if is_locked(d / job_name(m)))


def unsaved_work(cfg: Config, co: Checkout) -> str:
    """Why the checkout holds work that exists nowhere else (dirty tree, commits not on origin); "" when none."""
    if is_dirty(co.path):
        return f"{co.path} has uncommitted changes"
    branch = current_branch(co.path)
    if branch != cfg.repo(co.repo_name).default_branch:
        upstream = f"origin/{branch}"
        if not git_ok(co.path, "rev-parse", "-q", "--verify", upstream) or \
                git(co.path, "rev-list", "--count", f"{upstream}..HEAD") != "0":
            return f"{co.path}: branch {branch} has commits that are not on origin"
    return ""


def review_dir(cfg: Config, key: str, repo_name: str) -> Path:
    p = notes(cfg, key) / "review" / repo_name
    p.mkdir(parents=True, exist_ok=True)
    return p


def state_file(cfg: Config, key: str, repo_name: str) -> Path:
    return notes(cfg, key) / "state" / f"{repo_name}.json"


def ticket_state_file(cfg: Config, key: str) -> Path:
    return notes(cfg, key) / "state" / "_ticket.json"


def from_path(cfg: Config, path: str | Path) -> Checkout | None:
    """The checkout a path is in (or is), None when it is not under tickets/."""
    p = Path(path).resolve()
    try:
        rel = p.relative_to(cfg.tickets_dir.resolve())
    except ValueError:
        return None
    parts = rel.parts
    if len(parts) < 2:
        return None
    k = _dir_key(cfg, parts[0])
    if not k:
        return None
    tdir = cfg.tickets_dir / parts[0]
    return Checkout(k, parts[1], tdir / parts[1], tdir)
