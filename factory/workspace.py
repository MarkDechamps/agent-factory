"""Where tickets live: tickets/<KEY>-<slug>/<repo> checkouts and notes/<KEY>/. No network."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import Config


def key_regex(cfg: Config) -> re.Pattern:
    """Normalized ticket key in free text: SHOP-123 (Jira project) or GH-123 (GitHub key_prefix)."""
    prefix = cfg.tracker.project if cfg.tracker.type == "jira" else (cfg.tracker.key_prefix or "GH")
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(prefix)}-[0-9]+(?![0-9])", re.IGNORECASE)


def normalize_key(key: str) -> str:
    return key.upper()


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


def notes(cfg: Config, key: str) -> Path:
    p = cfg.notes_dir / key
    p.mkdir(parents=True, exist_ok=True)
    return p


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
