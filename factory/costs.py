"""Every headless Claude run records its cost here (.factory/costs.jsonl). `factory cost` reports it."""
from __future__ import annotations

import time
from collections import defaultdict
from datetime import date, datetime

from .config import Config
from .util import append_jsonl, read_jsonl


def record(cfg: Config, kind: str, key: str, repo: str, model: str, usd: float, turns: int = 0,
           job: str = "") -> None:
    """kind: the babysitter worker kind, or "job" for a job worker (then `job` is its name)."""
    entry = {"ts": time.time(), "kind": kind, "key": key, "repo": repo, "model": model, "usd": round(usd, 4),
             "turns": turns}
    append_jsonl(cfg.state_dir / "costs.jsonl", {**entry, "job": job} if job else entry)


def entries(cfg: Config) -> list[dict]:
    return read_jsonl(cfg.state_dir / "costs.jsonl")


def spent_today(cfg: Config) -> float:
    today = date.today()
    return sum(e["usd"] for e in entries(cfg) if datetime.fromtimestamp(e["ts"]).date() == today)


def report(cfg: Config, days: int = 30) -> str:
    since = time.time() - days * 86400
    rows = [e for e in entries(cfg) if e["ts"] >= since]
    if not rows:
        return f"no headless runs in the last {days} days"
    by_kind: dict[str, list[float]] = defaultdict(list)
    by_key: dict[str, float] = defaultdict(float)
    for e in rows:
        by_kind[e["kind"]].append(e["usd"])
        by_key[e["key"] or "-"] += e["usd"]
    lines = [f"last {days} days: ${sum(e['usd'] for e in rows):.2f} in {len(rows)} runs", "", "per job type:"]
    for kind, v in sorted(by_kind.items(), key=lambda kv: -sum(kv[1])):
        lines.append(f"  {kind:<12} {len(v):>4} runs  ${sum(v):>8.2f}  avg ${sum(v) / len(v):.2f}")
    lines += ["", "most expensive tickets:"]
    for key, usd in sorted(by_key.items(), key=lambda kv: -kv[1])[:10]:
        lines.append(f"  {key:<14} ${usd:.2f}")
    return "\n".join(lines)
