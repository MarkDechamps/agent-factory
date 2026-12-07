"""What needs the owner. `important` items run the notify command once; `info` items wait in the pane and the session-start
summary. Stored as .factory/inbox.jsonl (append-only events: add / done), so writers never rewrite each other's lines."""
from __future__ import annotations

import hashlib
import subprocess
import time
from dataclasses import dataclass

from .config import Config
from .util import append_jsonl, read_jsonl

IMPORTANT, INFO = "important", "info"


@dataclass(frozen=True)
class Item:
    id: str
    key: str              # ticket key, "" for factory-wide items
    level: str
    text: str             # self-contained: what happened and what the owner must decide or do
    action: str           # command or step that settles it, "" when answering in a session is enough
    created: float


def _path(cfg: Config):
    return cfg.state_dir / "inbox.jsonl"


def item_id(key: str, text: str) -> str:
    return hashlib.sha1(f"{key}\n{text}".encode()).hexdigest()[:10]


def open_items(cfg: Config, key: str | None = None) -> list[Item]:
    items: dict[str, Item] = {}
    for e in read_jsonl(_path(cfg)):
        if e["event"] == "add":
            items[e["id"]] = Item(e["id"], e["key"], e["level"], e["text"], e.get("action", ""), e["ts"])
        elif e["event"] == "done":
            items.pop(e["id"], None)
    out = [i for i in items.values() if key is None or i.key == key]
    return sorted(out, key=lambda i: (i.level != IMPORTANT, i.created))


def add(cfg: Config, key: str, level: str, text: str, action: str = "") -> Item:
    """Add an item unless the same one is still open. Important items notify the owner once."""
    iid = item_id(key, text)
    for existing in open_items(cfg, key):
        if existing.id == iid:
            return existing
    item = Item(iid, key, level, text, action, time.time())
    append_jsonl(_path(cfg), {"event": "add", "id": iid, "key": key, "level": level, "text": text,
                              "action": action, "ts": item.created})
    if level == IMPORTANT:
        notify(cfg, f"{key + ': ' if key else ''}{text}")
    return item


def done(cfg: Config, iid: str) -> bool:
    if not any(i.id == iid for i in open_items(cfg)):
        return False
    append_jsonl(_path(cfg), {"event": "done", "id": iid, "ts": time.time()})
    return True


def notify(cfg: Config, text: str) -> None:
    command = cfg.babysitter.notify
    if not command:
        return
    try:
        subprocess.run(["bash", "-c", command], input=text[:500], text=True, timeout=20, cwd=cfg.root,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        pass
