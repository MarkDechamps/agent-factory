"""Index of a repo's skills and agents: name, description and path per .claude/skills/*/SKILL.md, read from the front matter.

Agents get this index instead of every skill body, and open a skill only when it applies (the way Claude Code itself
loads skills: descriptions up front, the body on use).
"""
from __future__ import annotations

from pathlib import Path


def front_matter(text: str) -> dict[str, str]:
    """Top-level scalar keys of a YAML front matter block; folded/indented continuation lines are joined with spaces."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line[:1] in (" ", "\t") and key:
            out[key] = f"{out[key]} {line.strip()}".strip()
        elif ":" in line:
            key, value = (part.strip() for part in line.split(":", 1))
            out[key] = "" if value in (">", "|", ">-", "|-") else value.strip("'\"")
    return out


def _rows(paths: list[Path], fallback) -> str:
    rows = []
    for path in sorted(paths):
        meta = front_matter(path.read_text(errors="replace"))
        rows.append(f"- {meta.get('name') or fallback(path)} ({path}): {meta.get('description') or '(no description)'}")
    return "\n".join(rows)


def index(repo: Path) -> str:
    """One line per skill: `- name (path): description`. Empty string when the repo has none."""
    return _rows(list(repo.glob(".claude/skills/*/SKILL.md")), lambda p: p.parent.name)


def agents(repo: Path) -> str:
    """One line per agent in .claude/agents/*.md, same format as index()."""
    return _rows(list(repo.glob(".claude/agents/*.md")), lambda p: p.stem)
