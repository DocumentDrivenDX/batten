"""Declared aliases, messages, replies and the error type (CONTRACT-024)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
ROLES = frozenset({"system", "user", "assistant"})
MAX_MESSAGES = 64
MAX_MESSAGE_CHARS = 100_000
DEFAULT_OUTPUT_TOKENS = 1024


class ModelError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class AliasSpec:
    id: str
    purpose: str = ""
    max_output_tokens: int | None = None
    structured: bool = False


@dataclass(frozen=True)
class Message:
    role: str
    content: str


@dataclass(frozen=True)
class Request:
    model: str
    messages: tuple[Message, ...]
    max_output_tokens: int
    schema: Mapping[str, object] | None = None


@dataclass(frozen=True)
class Reply:
    text: str
    input_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None
    output_tokens: int | None

    def cost(self, estimate: int) -> int:
        known = (self.input_tokens or 0) + (self.output_tokens or 0)
        if self.input_tokens and self.output_tokens:
            return known
        return max(estimate, known)

    def audited(self) -> str:
        counts = (("in", self.input_tokens), ("out", self.output_tokens))
        return "".join(f" {name}={count}" for name, count in counts if count)


@dataclass(frozen=True)
class Completion:
    text: str
    usage: Usage
    value: object = None


def _alias(item: object) -> AliasSpec:
    if not isinstance(item, Mapping) or "id" not in item:
        raise ModelError("invalid_request", "alias")
    if not set(item) <= {"id", "purpose", "max_output_tokens", "structured"}:
        raise ModelError("invalid_request", "alias")
    ident, purpose = item["id"], item.get("purpose", "")
    cap, structured = item.get("max_output_tokens"), item.get("structured", False)
    valid = (
        isinstance(ident, str)
        and NAME.fullmatch(ident) is not None
        and isinstance(purpose, str)
        and (cap is None or (type(cap) is int and cap >= 1))
        and isinstance(structured, bool)
    )
    if not valid:
        raise ModelError("invalid_request", "alias")
    return AliasSpec(str(ident), str(purpose), cap, bool(structured))


def parse_aliases(settings: object) -> tuple[AliasSpec, ...]:
    if not isinstance(settings, Mapping) or set(settings) != {"aliases"}:
        raise ModelError("invalid_request", "settings")
    items = settings["aliases"]
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        raise ModelError("invalid_request", "aliases")
    found = tuple(_alias(item) for item in items)
    if len({a.id for a in found}) != len(found):
        raise ModelError("invalid_request", "aliases")
    return found
