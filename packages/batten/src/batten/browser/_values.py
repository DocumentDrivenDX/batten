"""Declared sources, the operator's approval and the render value types (CONTRACT-025)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
PERSON = re.compile(r"[A-Za-z0-9_.@-]{1,128}")
FORMATS = frozenset({"png", "pdf"})
MAGIC = {"png": b"\x89PNG\r\n\x1a\n", "pdf": b"%PDF-"}
TYPES = {"png": "image/png", "pdf": "application/pdf"}
BARRED_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".corp")
MAX_PATH = 2048


class BrowserError(Exception):
    """A refusal with a stable code: `unknown_source`, `egress_refused`, `render_limit`,
    `unavailable`, `invalid_request`, `permission_denied` or `capability_unavailable`.
    `egress_refused` never says why: no reason, address or resolution detail."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


class Refused(Exception):
    """Raised by a sandbox or its proxy when any request was blocked. It carries nothing."""


@dataclass(frozen=True)
class SourceSpec:
    """A declared render source. It names no address, credential or backend."""

    id: str
    connection: str | None = None


@dataclass(frozen=True)
class Declaration:
    sources: tuple[SourceSpec, ...] = ()
    formats: frozenset[str] = FORMATS
    max_pages: int | None = None


@dataclass(frozen=True)
class Limits:
    """Ceilings. The operator sets them; a declaration may only lower `max_pages`."""

    wall_clock_ms: int = 30_000
    memory_bytes: int = 1 << 30
    output_bytes: int = 10 << 20
    viewport: tuple[int, int] = (3840, 2160)
    requests: int = 200
    pages: int = 20
    concurrency: int = 2
    per_minute: int = 30
    refusal_floor_ms: int = 1000


@dataclass(frozen=True)
class Job:
    """What a sandbox is asked to do. The URL is built from approved parts only."""

    id: str
    url: str
    format: str
    viewport: tuple[int, int]
    wall_clock_ms: int
    memory_bytes: int
    output_bytes: int
    requests: int
    pages: int
    proxy: str
    sandbox: str
    profile: str
    hosts: tuple[str, ...] = field(default=())


@dataclass(frozen=True)
class Rendered:
    data: bytes
    format: str
    content_type: str
    duration_ms: int


def host_ok(host: str) -> bool:
    """A public-looking DNS name: no IP literal in any encoding, no single label, no
    local-only suffix. The proxy is the real boundary; this refuses the obvious early."""
    if host != host.lower() or len(host) > 253 or host.endswith("."):
        return False
    labels = host.split(".")
    if len(labels) < 2 or not all(LABEL.fullmatch(part) for part in labels):
        return False
    if not labels[-1].isalpha() or host.endswith(BARRED_SUFFIXES):
        return False
    return host != "localhost"


def split_entry(entry: str) -> tuple[str, str]:
    """`host` or `host/prefix` into the host and a prefix ('' or '/segment...')."""
    host, slash, rest = entry.partition("/")
    return host, (slash + rest).rstrip("/") if slash else ""


def _source(item: object) -> SourceSpec:
    if not isinstance(item, Mapping) or "id" not in item:
        raise BrowserError("invalid_request", "source")
    if not set(item) <= {"id", "connection"}:
        raise BrowserError("invalid_request", "source")
    ident, link = item["id"], item.get("connection")
    if not isinstance(ident, str) or not NAME.fullmatch(ident):
        raise BrowserError("invalid_request", "source")
    if link is not None and (not isinstance(link, str) or not NAME.fullmatch(link)):
        raise BrowserError("invalid_request", "source")
    return SourceSpec(ident, link)


def parse_declaration(settings: object) -> Declaration:
    """Validate `{sources: [...], formats?: [...], max_pages?: int}`."""
    if not isinstance(settings, Mapping) or "sources" not in settings:
        raise BrowserError("invalid_request", "settings")
    if not set(settings) <= {"sources", "formats", "max_pages"}:
        raise BrowserError("invalid_request", "settings")
    items = settings["sources"]
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)) or not items:
        raise BrowserError("invalid_request", "sources")
    found = tuple(_source(item) for item in items)
    if len({s.id for s in found}) != len(found):
        raise BrowserError("invalid_request", "sources")
    formats, pages = settings.get("formats", sorted(FORMATS)), settings.get("max_pages")
    if (
        not isinstance(formats, Sequence)
        or isinstance(formats, (str, bytes))
        or not formats
        or not set(formats) <= FORMATS
    ):
        raise BrowserError("invalid_request", "formats")
    if pages is not None and (type(pages) is not int or pages < 1):
        raise BrowserError("invalid_request", "max_pages")
    return Declaration(found, frozenset(formats), pages)
