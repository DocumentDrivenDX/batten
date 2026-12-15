"""Named statements: the reviewed SELECTs an application declares and runs by id (CONTRACT-017).

The text checks here catch mistakes before review. They are not a SQL parser: what holds a
statement to its tables is the approval of its exact text and the person's own grants."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from ._values import NAME, GovernedError, Scalar, SourceSpec, parse_sources

MAX_TEXT = 8000
MAX_LIMIT = 1000
TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
}
_PARAMETER = re.compile(r"[a-z][a-z0-9_]{0,62}")
_LITERAL = re.compile(r"'[^']*'")
_PLACE = re.compile(r"\{([^{}]*)\}")
_MARK = re.compile(r":+([A-Za-z_]\w*)")
_REFUSED = re.compile(r"""[;\\"`]|--|/\*""")
_RELATION = re.compile(r"\b(?:from|join)\b(?!\s*[({])", re.IGNORECASE)


@dataclass(frozen=True)
class StatementSpec:
    """`text` names tables only as `{source-id}`; `sources` is read from it."""

    id: str
    text: str
    sources: tuple[str, ...]
    parameters: Mapping[str, str] = field(default_factory=dict)
    limit: int = 100


@dataclass(frozen=True)
class NamedRead:
    """One run of a declared statement: its sources resolved and its values checked."""

    text: str
    sources: tuple[SourceSpec, ...]
    values: Mapping[str, Scalar]
    limit: int


def _check_text(text: str, parameters: Mapping[str, str]) -> tuple[str, ...]:
    """The source ids the text reads, or a refusal."""
    bare = _LITERAL.sub("''", text)
    places = _PLACE.findall(bare)
    marks = [m for m in _MARK.finditer(bare) if not m.group().startswith("::")]
    sound = (
        0 < len(text) <= MAX_TEXT
        and _REFUSED.search(text) is None
        and bare.count("'") % 2 == 0
        and re.match(r"\s*select\b", text, re.IGNORECASE) is not None
        and _RELATION.search(bare) is None
        and bool(places)
        and text.count("{") == text.count("}") == len(places)
        and {m.group(1) for m in marks} == set(parameters)
    )
    if not sound:
        raise GovernedError("invalid_request", "statement")
    return tuple(dict.fromkeys(places))


def _statement(item: object, sources: set[str]) -> StatementSpec:
    if (
        not isinstance(item, Mapping)
        or not {"id", "text"} <= item.keys()
        or not set(item) <= {"id", "text", "parameters", "limit"}
    ):
        raise GovernedError("invalid_request", "statement")
    ident, text, limit = item["id"], item["text"], item.get("limit", 100)
    raw = item.get("parameters", {})
    if (
        not isinstance(ident, str)
        or NAME.fullmatch(ident) is None
        or not isinstance(text, str)
        or type(limit) is not int
        or not 1 <= limit <= MAX_LIMIT
        or not isinstance(raw, Mapping)
        or any(
            not isinstance(name, str)
            or _PARAMETER.fullmatch(name) is None
            or not isinstance(kind, str)
            or kind not in TYPES
            for name, kind in raw.items()
        )
    ):
        raise GovernedError("invalid_request", "statement")
    parameters = {str(k): str(v) for k, v in raw.items()}
    reads = _check_text(text, parameters)
    if not set(reads) <= sources:
        raise GovernedError("unknown_source", ident)
    return StatementSpec(ident, text, reads, MappingProxyType(parameters), limit)


def parse_statements(settings: object) -> tuple[StatementSpec, ...]:
    """The statements of a settings object; none when there is no object or no list."""
    if not isinstance(settings, Mapping) or "statements" not in settings:
        return ()
    items = settings["statements"]
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        raise GovernedError("invalid_request", "statements")
    sources = {s.id for s in parse_sources(settings.get("sources"))}
    found = tuple(_statement(item, sources) for item in items)
    if len({s.id for s in found}) != len(found):
        raise GovernedError("invalid_request", "statements")
    return found


def bind_values(spec: StatementSpec, values: object) -> dict[str, Scalar]:
    """Exactly the declared parameters, each of its declared type."""
    if not isinstance(values, Mapping) or set(values) != set(spec.parameters):
        raise GovernedError("invalid_request", "parameters")
    found: dict[str, Scalar] = {}
    for name, kind in spec.parameters.items():
        value = values[name]
        if not isinstance(value, TYPES[kind]) or (
            isinstance(value, bool) and kind != "boolean"
        ):
            raise GovernedError("invalid_request", "parameters")
        if kind == "number":
            value = float(value)
            if not math.isfinite(value):
                raise GovernedError("invalid_request", "parameters")
        found[name] = value
    return found
