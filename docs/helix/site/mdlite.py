"""The guide's small Markdown subset: headings, paragraphs, lists, tables, fenced code and
inline code, bold, italics and links. Stdlib only; `build.py` supplies the link resolver."""

from __future__ import annotations

import html
import re
from collections.abc import Callable


def refuse(url: str) -> str:
    raise ValueError(f"No link resolver is set for {url}")


resolver: Callable[[str], str] = refuse

INLINE_CODE = re.compile(r"`([^`]+)`")
BOLD = re.compile(r"\*\*([^*]+)\*\*")
ITALIC = re.compile(r"(?<![\w*])\*([^*\s][^*]*)\*(?![\w*])")
LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
ITEM = re.compile(r"^([-*]|\d+\.) +(.*)$")


def inline(text: str) -> str:
    """Render the guide's escaped Markdown subset: code spans, bold, italics and links."""
    kept: list[str] = []

    def keep(match: re.Match[str]) -> str:
        kept.append(f"<code>{html.escape(match.group(1))}</code>")
        return f"\0{len(kept) - 1}\0"

    def link(match: re.Match[str]) -> str:
        label, url = match.groups()
        target = html.escape(resolver(html.unescape(url)), quote=True)
        return f'<a href="{target}">{label}</a>'

    spaced = INLINE_CODE.sub(keep, text)
    escaped = html.escape(spaced, quote=False)
    escaped = LINK.sub(link, escaped)
    escaped = ITALIC.sub(r"<em>\1</em>", BOLD.sub(r"<strong>\1</strong>", escaped))
    return re.sub(r"\0(\d+)\0", lambda m: kept[int(m.group(1))], escaped)


def anchor_for(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def cells(row: str) -> list[str]:
    return [c.strip() for c in row.strip().strip("|").split("|")]


def table(rows: list[str]) -> str:
    head, body = cells(rows[0]), [cells(r) for r in rows[2:]]
    if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells(rows[1])):
        raise ValueError(f"Table without a separator row: {rows[0]}")
    top = "".join(f"<th>{inline(c)}</th>" for c in head)
    lines = "".join(
        "<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>" for row in body
    )
    return f'<div class="table-wrap"><table><thead><tr>{top}</tr></thead><tbody>{lines}</tbody></table></div>'


NESTED = re.compile(r"^ +([-*]|\d+\.) +(.*)$")


def listing(lines: list[str]) -> str:
    ordered = lines[0].lstrip()[0].isdigit()
    items: list[list[str]] = []
    for line in lines:
        match = ITEM.match(line)
        child = NESTED.match(line)
        if match is not None:
            items.append([match.group(2)])
        elif child is not None and items:
            items[-1].append(child.group(2))
        elif line.startswith(" ") and items:
            items[-1][-1] += " " + line.strip()
        else:
            raise ValueError(f"Unsupported list line: {line!r}")
    tag = "ol" if ordered else "ul"
    rows = []
    for item in items:
        inner = "".join(f"<li>{inline(c)}</li>" for c in item[1:])
        rows.append(
            f"<li>{inline(item[0])}" + (f"<ul>{inner}</ul>" if inner else "") + "</li>"
        )
    return f"<{tag}>" + "".join(rows) + f"</{tag}>"


def take(lines: list[str], start: int, keep: Callable[[str], bool]) -> int:
    end = start
    while end < len(lines) and keep(lines[end]):
        end += 1
    return end


def fence(lines: list[str], start: int) -> tuple[str, int]:
    end = take(lines, start + 1, lambda line: not line.startswith("```"))
    if end == len(lines):
        raise ValueError("Unclosed code fence")
    code = html.escape("\n".join(lines[start + 1 : end]))
    return f"<pre><code>{code}</code></pre>", end + 1


def heading(line: str) -> tuple[str, tuple[str, str] | None]:
    level = 2 if line.startswith("## ") else 3
    title = line[level + 1 :].strip()
    anchor = anchor_for(title)
    tag = f'<h{level} id="{anchor}">{html.escape(title)}</h{level}>'
    return tag, ((anchor, title) if level == 2 else None)


def block(lines: list[str], start: int) -> tuple[str, int]:
    """The block that starts at `start`, as HTML, and where the next one begins."""
    line = lines[start]
    if line.startswith("```"):
        return fence(lines, start)
    if line.startswith("|"):
        end = take(lines, start, lambda row: row.startswith("|"))
        return table(lines[start:end]), end
    end = take(
        lines,
        start + 1,
        lambda row: (
            bool(row.strip()) and (bool(ITEM.match(row)) or row.startswith(" "))
        ),
    )
    return listing(lines[start:end]), end


def markdown(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Headings, paragraphs, bullet and numbered lists (two levels), tables, fenced code."""
    lines = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip().splitlines()
    chunks: list[str] = []
    toc: list[tuple[str, str]] = []
    paragraph: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        structural = line.startswith(("```", "|", "# ", "## ", "### ")) or ITEM.match(
            line
        )
        if paragraph and (structural or not line.strip()):
            chunks.append("<p>" + inline(" ".join(paragraph)) + "</p>")
            paragraph = []
        if not line.strip() or line.startswith("# "):
            i += 1
        elif line.startswith(("## ", "### ")):
            tag, entry = heading(line)
            chunks.append(tag)
            toc.extend([entry] if entry else [])
            i += 1
        elif structural:
            tag, i = block(lines, i)
            chunks.append(tag)
        else:
            paragraph.append(line.strip())
            i += 1
    if paragraph:
        chunks.append("<p>" + inline(" ".join(paragraph)) + "</p>")
    return "\n".join(chunks), toc
