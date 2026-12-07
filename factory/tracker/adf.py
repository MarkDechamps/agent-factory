"""Atlassian Document Format ↔ Markdown-ish text. Simple on purpose: readable output, not a full renderer."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

Node = dict[str, Any]


# ---------- ADF → text

def to_text(doc: Node | str | None) -> str:
    """Readable Markdown-ish text of an ADF document (plain strings pass through)."""
    if not doc:
        return ""
    if isinstance(doc, str):
        return doc
    return _blocks(doc.get("content", [])).strip()


def _blocks(nodes: list[Node]) -> str:
    return "\n\n".join(t for t in (_block(n) for n in nodes) if t)


def _block(node: Node) -> str:
    kind, content, attrs = node.get("type"), node.get("content", []), node.get("attrs", {})
    if kind == "heading":
        return "#" * int(attrs.get("level", 1)) + " " + _inline(content)
    if kind in ("bulletList", "orderedList"):
        return _list(node, "")
    if kind == "codeBlock":
        return f"```{attrs.get('language') or ''}\n{_inline(content)}\n```"
    if kind == "blockquote":
        return "\n".join("> " + line for line in _blocks(content).splitlines())
    if kind == "rule":
        return "---"
    if kind == "table":
        return "\n".join(_table_row(row) for row in content)
    if kind in ("mediaSingle", "mediaGroup"):
        return "[attachment]"
    if kind in ("panel", "expand", "nestedExpand", "layoutSection", "layoutColumn"):
        return _blocks(content)
    return _inline(content)


def _table_row(row: Node) -> str:
    return "| " + " | ".join(_blocks(cell.get("content", [])).replace("\n", " ") for cell in row.get("content", [])) + " |"


def _list(node: Node, indent: str) -> str:
    ordered = node.get("type") == "orderedList"
    start = int(node.get("attrs", {}).get("order", 1) or 1)
    lines = []
    for i, item in enumerate(node.get("content", [])):
        marker = f"{start + i}." if ordered else "-"
        text_parts, nested = [], []
        for child in item.get("content", []):
            if child.get("type") in ("bulletList", "orderedList"):
                nested.append(_list(child, indent + "  "))
            else:
                text_parts.append(_block(child))
        lines.append(f"{indent}{marker} " + ("\n" + indent + "  ").join(text_parts))
        lines.extend(nested)
    return "\n".join(lines)


def _inline(nodes: list[Node]) -> str:
    return "".join(_inline_node(n) for n in nodes)


def _inline_node(node: Node) -> str:
    kind, attrs = node.get("type"), node.get("attrs", {})
    if kind == "text":
        return _marked(node.get("text", ""), node.get("marks", []))
    if kind == "hardBreak":
        return "\n"
    if kind == "mention":
        name = str(attrs.get("text") or attrs.get("id", ""))
        return name if name.startswith("@") else "@" + name
    if kind == "emoji":
        return attrs.get("text") or attrs.get("shortName", "")
    if kind in ("inlineCard", "blockCard"):
        return attrs.get("url", "")
    if kind == "status":
        return f"[{attrs.get('text', '')}]"
    if kind == "date":
        return _date(attrs.get("timestamp"))
    return _inline(node.get("content", []))


def _marked(text: str, marks: list[Node]) -> str:
    for mark in marks:
        kind = mark.get("type")
        if kind == "code":
            text = f"`{text}`"
        elif kind == "strong":
            text = f"**{text}**"
        elif kind == "em":
            text = f"_{text}_"
        elif kind == "strike":
            text = f"~~{text}~~"
        elif kind == "link":
            href = mark.get("attrs", {}).get("href", "")
            text = href if text == href else f"[{text}]({href})"
    return text


def _date(timestamp: Any) -> str:
    try:
        return datetime.fromtimestamp(int(timestamp) / 1000, timezone.utc).date().isoformat()
    except (TypeError, ValueError):
        return str(timestamp or "")


# ---------- Markdown → ADF

_FENCE = re.compile(r"^\s*```\s*([\w+-]*)\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_ITEM = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_INLINE = re.compile(
    r"\*\*(?P<strong>.+?)\*\*"
    r"|`(?P<code>[^`]+)`"
    r"|\[(?P<label>[^\]]+)\]\((?P<href>[^)\s]+)\)"
    r"|(?<![\w*])\*(?P<em>[^*\s](?:[^*]*[^*\s])?)\*(?![\w*])"
    r"|(?<![\w_])_(?P<em2>[^_\s](?:[^_]*[^_\s])?)_(?![\w_])"
    r"|(?P<url>https?://[^\s)\]>]+)"
)


def from_markdown(markdown: str) -> Node:
    """ADF document from simple Markdown: headings, paragraphs, (nested) lists, code fences, quotes, rules, tables
    (as text rows), bold, italics, inline code, links."""
    return {"type": "doc", "version": 1, "content": _md_blocks(markdown.strip("\n").splitlines())}


def _md_blocks(lines: list[str]) -> list[Node]:
    blocks: list[Node] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif fence := _FENCE.match(line):
            end = next((j for j in range(i + 1, len(lines)) if _FENCE.match(lines[j])), len(lines))
            blocks.append(_code_block("\n".join(lines[i + 1:end]), fence.group(1)))
            i = end + 1
        elif heading := _HEADING.match(line):
            blocks.append({"type": "heading", "attrs": {"level": len(heading.group(1))},
                           "content": _md_inline(heading.group(2).strip())})
            i += 1
        elif _RULE.match(line):
            blocks.append({"type": "rule"})
            i += 1
        elif _ITEM.match(line):
            end = _list_end(lines, i)
            blocks.append(_md_list(lines[i:end]))
            i = end
        elif line.lstrip().startswith(">"):
            end = _run_end(lines, i, lambda s: s.lstrip().startswith(">"))
            quoted = [re.sub(r"^\s*>\s?", "", s) for s in lines[i:end]]
            blocks.append({"type": "blockquote", "content": _md_blocks(quoted)})
            i = end
        elif line.lstrip().startswith("|"):
            end = _run_end(lines, i, lambda s: s.lstrip().startswith("|"))
            blocks.append(_table_paragraph(lines[i:end]))
            i = end
        else:
            end = _run_end(lines, i + 1, lambda s: bool(s.strip()) and not _starts_block(s))
            blocks.append(_paragraph(lines[i:end]))
            i = end
    return blocks


def _starts_block(line: str) -> bool:
    stripped = line.lstrip()
    return bool(_FENCE.match(line) or _HEADING.match(line) or _ITEM.match(line) or _RULE.match(line)
                or stripped.startswith((">", "|")))


def _run_end(lines: list[str], start: int, belongs) -> int:
    end = start
    while end < len(lines) and belongs(lines[end]):
        end += 1
    return end


def _list_end(lines: list[str], start: int) -> int:
    """End of a list: items, indented lines, and blank lines followed by an indented line or an item of the same kind."""
    ordered = _ordered(lines[start])
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if _ITEM.match(line) or (line.strip() and line[:1].isspace()):
            end += 1
        elif not line.strip():
            following = next((s for s in lines[end:] if s.strip()), "")
            if not (following[:1].isspace() or (_ITEM.match(following) and _ordered(following) == ordered)):
                break
            end += 1
        else:
            break
    return end


def _ordered(item_line: str) -> bool:
    return _ITEM.match(item_line).group(2)[0].isdigit()


def _md_list(lines: list[str]) -> Node:
    root: Node | None = None
    stack: list[tuple[int, Node]] = []      # (indent, list node), outermost first
    for line in lines:
        item = _ITEM.match(line)
        if not item:
            if line.strip() and stack:
                last_paragraph = stack[-1][1]["content"][-1]["content"][0]
                last_paragraph["content"] += [{"type": "hardBreak"}, *_md_inline(line.strip())]
            continue
        indent, ordered = len(item.group(1).expandtabs(4)), _ordered(line)
        while len(stack) > 1 and indent < stack[-1][0]:
            stack.pop()
        if root is None:
            root = _list_node(ordered, item.group(2))
            stack = [(indent, root)]
        elif indent > stack[-1][0]:
            nested = _list_node(ordered, item.group(2))
            stack[-1][1]["content"][-1]["content"].append(nested)
            stack.append((indent, nested))
        stack[-1][1]["content"].append({"type": "listItem", "content": [_paragraph([item.group(3)])]})
    assert root is not None
    return root


def _list_node(ordered: bool, marker: str) -> Node:
    if not ordered:
        return {"type": "bulletList", "content": []}
    return {"type": "orderedList", "attrs": {"order": int(marker.rstrip(".)"))}, "content": []}


def _code_block(text: str, language: str) -> Node:
    node: Node = {"type": "codeBlock", "attrs": {"language": language} if language else {}}
    node["content"] = [{"type": "text", "text": text}] if text else []
    return node


def _paragraph(lines: list[str]) -> Node:
    content: list[Node] = []
    for n, line in enumerate(lines):
        if n:
            content.append({"type": "hardBreak"})
        content.extend(_md_inline(line.strip()))
    return {"type": "paragraph", "content": content}


def _table_paragraph(lines: list[str]) -> Node:
    rows = [line.strip().strip("|") for line in lines if not _TABLE_SEPARATOR.match(line)]
    return _paragraph([" | ".join(cell.strip() for cell in row.split("|")) for row in rows])


def _md_inline(text: str) -> list[Node]:
    nodes: list[Node] = []
    pos = 0
    for m in _INLINE.finditer(text):
        if m.start() > pos:
            nodes.append(_text(text[pos:m.start()]))
        nodes.append(_inline_match(m))
        pos = m.end()
    if pos < len(text):
        nodes.append(_text(text[pos:]))
    return nodes


def _inline_match(m: re.Match) -> Node:
    if m.group("strong") is not None:
        return _text(m.group("strong"), {"type": "strong"})
    if m.group("code") is not None:
        return _text(m.group("code"), {"type": "code"})
    if m.group("label") is not None:
        return _text(m.group("label"), {"type": "link", "attrs": {"href": m.group("href")}})
    if m.group("url") is not None:
        return _text(m.group("url"), {"type": "link", "attrs": {"href": m.group("url")}})
    return _text(m.group("em") or m.group("em2"), {"type": "em"})


def _text(text: str, mark: Node | None = None) -> Node:
    node: Node = {"type": "text", "text": text}
    if mark:
        node["marks"] = [mark]
    return node
