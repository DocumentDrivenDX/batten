"""What a directory answers with, the bounds on a call, and the error type (CONTRACT-036)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")
KINDS = ("self", "people", "groups", "members")
"""What a call shows. Each call needs exactly one of them declared and granted."""

MAX_PAGE, DEFAULT_PAGE = 100, 50
MAX_LISTING = 1000
MAX_CALLS, MAX_ENTRIES = 10, 500
MIN_TEXT, MAX_TEXT = 2, 64
MAX_ID = 256
MAX_CURSOR = 512


class DirectoryError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class UserIdentity:
    id: str
    subject: str | None = None
    login: str | None = None
    display_name: str | None = None
    active: bool | None = None


@dataclass(frozen=True)
class GroupIdentity:
    id: str
    display_name: str | None = None


@dataclass(frozen=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    next_cursor: str | None = None
    truncated: bool = False


@dataclass(frozen=True)
class Found(Generic[T]):
    items: tuple[T, ...]
    next: int | None = None


def parse_directory(settings: object) -> frozenset[str]:
    read = settings.get("read") if isinstance(settings, Mapping) else None
    if (
        not isinstance(settings, Mapping)
        or set(settings) != {"read"}
        or not isinstance(read, (list, tuple))
        or not read
        or any(kind not in KINDS for kind in read)
        or len(set(read)) != len(read)
    ):
        raise DirectoryError("invalid_request", "directory")
    return frozenset(read)


def check_id(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= MAX_ID
        or not value.isprintable()
    ):
        raise DirectoryError("invalid_request", "id")
    return value


def check_text(value: object) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if (
        not MIN_TEXT <= len(text) <= MAX_TEXT
        or not text.isprintable()
        or '"' in text
        or "\\" in text
    ):
        raise DirectoryError("invalid_request", "text")
    return text


def check_limit(value: object) -> int:
    if type(value) is not int or not 1 <= value <= MAX_PAGE:
        raise DirectoryError("invalid_request", "limit")
    return value


def _digest(argument: str | None) -> str:
    return hashlib.sha256(json.dumps(argument).encode()).hexdigest()[:32]


def make_cursor(method: str, argument: str | None, position: int) -> str:
    body = json.dumps([method, _digest(argument), position], separators=(",", ":"))
    return base64.urlsafe_b64encode(body.encode()).decode()


def read_cursor(cursor: object, method: str, argument: str | None) -> int:
    if cursor is None:
        return 0
    if isinstance(cursor, str) and len(cursor) <= MAX_CURSOR:
        try:
            body = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        except (binascii.Error, ValueError, RecursionError):
            body = None
        position = body[2] if isinstance(body, list) and len(body) == 3 else None
        if (
            type(position) is int
            and 0 < position < MAX_LISTING
            and cursor == make_cursor(method, argument, position)
        ):
            return position
    raise DirectoryError("invalid_request", "cursor")
