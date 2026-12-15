"""Declared collections, items, matches and the error type (CONTRACT-026)."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
IDENT = re.compile(r"[A-Za-z0-9._:-]{1,128}")
METRICS = frozenset({"cosine", "dot", "l2"})
MAX_DIMENSIONS = 8192
MAX_TEXT = 65_536  # characters of text an item or a search may carry
MAX_WORD = 128  # characters of a word that count; the rest is cut
WORD = re.compile(r"[^\W_]+")
EVERYONE = "*"
Scalar = str | int | float | bool | None
FLOAT32_MAX = 3.4028234663852886e38


class VectorError(Exception):
    """A refusal with a stable code: `unknown_collection`, `invalid_value`,
    `limit_exceeded`, `unavailable`, `invalid_request`, `permission_denied` or
    `capability_unavailable`; extraction adds `unsupported_media_type` and `unreadable`.
    It never carries a vector, text, a field value or a reader list."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class CollectionSpec:
    id: str
    dimensions: int
    metric: str = "cosine"
    filter_fields: tuple[str, ...] = ()
    text: bool = False  # items may carry text, and `search` finds them by its words


@dataclass(frozen=True)
class Item:
    """`readers` are the identities that may see the source record, or `("*",)` for everyone."""

    id: str
    vector: Sequence[float]
    readers: Sequence[str]
    fields: Mapping[str, Scalar] = field(default_factory=dict)
    text: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Match:
    id: str
    score: float
    fields: Mapping[str, Scalar]


def _name(value: object) -> str:
    if not isinstance(value, str) or NAME.fullmatch(value) is None:
        raise VectorError("invalid_request", "name")
    return value


def _collection(item: object) -> CollectionSpec:
    if not isinstance(item, Mapping) or not {"id", "dimensions"} <= item.keys():
        raise VectorError("invalid_request", "collection")
    if not set(item) <= {"id", "dimensions", "metric", "filter_fields", "text"}:
        raise VectorError("invalid_request", "collection")
    dims, metric = item["dimensions"], item.get("metric", "cosine")
    fields, text = item.get("filter_fields", ()), item.get("text", False)
    if (
        type(dims) is not int
        or not 1 <= dims <= MAX_DIMENSIONS
        or metric not in METRICS
        or type(text) is not bool
    ):
        raise VectorError("invalid_request", "collection")
    if not isinstance(fields, Sequence) or isinstance(fields, (str, bytes)):
        raise VectorError("invalid_request", "filter_fields")
    names = tuple(_name(f) for f in fields)
    if len(set(names)) != len(names):
        raise VectorError("invalid_request", "filter_fields")
    return CollectionSpec(_name(item["id"]), dims, str(metric), names, text)


def parse_collections(settings: object) -> tuple[CollectionSpec, ...]:
    """Validate the requirement settings object, `{"collections": [...]}`."""
    if not isinstance(settings, Mapping) or set(settings) != {"collections"}:
        raise VectorError("invalid_request", "settings")
    items = settings["collections"]
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        raise VectorError("invalid_request", "collections")
    found = tuple(_collection(i) for i in items)
    if len({c.id for c in found}) != len(found):
        raise VectorError("invalid_request", "collections")
    return found


def storable_text(value: str) -> bool:
    """Text every store can hold: no NUL and no lone surrogate (PostgreSQL `text` and
    `jsonb` refuse both)."""
    if "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def words(text: str) -> tuple[str, ...]:
    """The words keyword search compares, in order. Every provider uses these, so they agree
    on what matches: runs of letters and digits, case folded, with no stemming, no stop
    words and no segmentation of scripts written without spaces."""
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())
    return tuple(word[:MAX_WORD] for word in WORD.findall(folded))


def check_text(text: object) -> str:
    if not isinstance(text, str) or not storable_text(text):
        raise VectorError("invalid_value", "text")
    if len(text) > MAX_TEXT:
        raise VectorError("limit_exceeded", "text")
    return text


def check_vector(vector: object, dimensions: int) -> tuple[float, ...]:
    """A vector of exactly `dimensions` finite numbers."""
    if not isinstance(vector, Sequence) or isinstance(vector, (str, bytes)):
        raise VectorError("invalid_value", "vector")
    if len(vector) != dimensions:
        raise VectorError("invalid_value", "dimensions")
    numbers = []
    for x in vector:
        if (
            isinstance(x, bool)
            or not isinstance(x, (int, float))
            or not math.isfinite(x)
            or abs(x) > FLOAT32_MAX  # pgvector stores float4
        ):
            raise VectorError("invalid_value", "vector")
        numbers.append(float(x))
    return tuple(numbers)
