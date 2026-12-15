"""Turning a stored document into passages to index (CONTRACT-026, extractor port).

Batten ships the port, its checks and a plain-text extractor. A PDF or office extractor is
the application's or operator's own object behind `Extractor`. Nothing here embeds,
stores or schedules."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from ._values import MAX_TEXT, VectorError, storable_text

BREAK = re.compile(r"\n[ \t]*\n\s*")


@dataclass(frozen=True)
class Locator:
    """Where a passage came from: pages counted from 1, both ends included, or character
    offsets in the decoded text, `end` excluded."""

    kind: Literal["page", "offset"]
    start: int
    end: int


@dataclass(frozen=True)
class Passage:
    text: str = field(repr=False)
    locator: Locator


@dataclass(frozen=True)
class ExtractLimits:
    """Host caps: document size, passages per document and characters per passage."""

    max_bytes: int = 16 * 1024 * 1024
    max_passages: int = 5_000
    max_chars: int = 8_000

    def __post_init__(self) -> None:
        values = (self.max_bytes, self.max_passages, self.max_chars)
        if any(type(v) is not int or v < 1 for v in values) or (
            self.max_chars > MAX_TEXT
        ):
            raise ValueError("unsupported extraction limits")


class Extractor(Protocol):
    """Reads documents of `media_types`. It refuses bytes it cannot read with
    `VectorError("unreadable")`; it never returns part of a document as if it were all."""

    @property
    def media_types(self) -> frozenset[str]: ...

    async def extract(
        self, data: bytes, media_type: str, limits: ExtractLimits
    ) -> Sequence[Passage]: ...


async def extract_passages(
    extractor: Extractor,
    data: bytes,
    media_type: str,
    limits: ExtractLimits = ExtractLimits(),
) -> tuple[Passage, ...]:
    """The document's passages in order, checked against `limits`. A document over a limit
    is refused, not cut short."""
    kind = media_type.split(";", 1)[0].strip().lower()
    if kind not in extractor.media_types:
        raise VectorError("unsupported_media_type")
    if len(data) > limits.max_bytes:
        raise VectorError("limit_exceeded", "bytes")
    try:
        found = tuple(await extractor.extract(data, kind, limits))
    except VectorError:
        raise
    except Exception:
        raise VectorError("unreadable") from None
    if len(found) > limits.max_passages:
        raise VectorError("limit_exceeded", "passages")
    first = {"page": 1, "offset": 0}
    last = 0
    for passage in found:
        at = passage.locator
        if len(passage.text) > limits.max_chars:
            raise VectorError("limit_exceeded", "passage")
        if (
            not passage.text.strip()
            or not storable_text(passage.text)
            or at.kind != found[0].locator.kind
            or not max(first[at.kind], last) <= at.start <= at.end
        ):
            raise VectorError("unreadable", "passage")
        last = at.start
    return found


class PlainText:
    """UTF-8 text and Markdown, unparsed. Paragraphs are packed into passages of up to
    `target` characters; a longer paragraph is split at white space."""

    media_types = frozenset({"text/plain", "text/markdown"})

    def __init__(self, target: int = 2_000) -> None:
        if not 1 <= target <= MAX_TEXT:
            raise ValueError("unsupported passage size")
        self._target = target

    async def extract(
        self, data: bytes, media_type: str, limits: ExtractLimits
    ) -> Sequence[Passage]:
        return await asyncio.to_thread(self._extract, data, limits)

    def _extract(self, data: bytes, limits: ExtractLimits) -> list[Passage]:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise VectorError("unreadable", "encoding") from None
        size = min(self._target, limits.max_chars)
        found: list[Passage] = []
        at = 0
        while at < len(text):
            end = self._end(text, at, size)
            body = text[at:end]
            start = at + len(body) - len(body.lstrip())
            if kept := body.strip():
                if len(found) == limits.max_passages:
                    raise VectorError("limit_exceeded", "passages")
                stop = start + len(kept)
                found.append(Passage(kept, Locator("offset", start, stop)))
            at = end
        return found

    @staticmethod
    def _end(text: str, at: int, size: int) -> int:
        """The last paragraph break in the window, else the last white space, else its end."""
        if len(text) - at <= size:
            return len(text)
        window = text[at : at + size]
        breaks = [
            m.start() for m in BREAK.finditer(window) if window[: m.start()].strip()
        ]
        if breaks:
            return at + breaks[-1]
        for index in range(len(window) - 1, 0, -1):
            if window[index].isspace() and window[:index].strip():
                return at + index
        return at + size
