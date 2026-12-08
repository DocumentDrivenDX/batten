"""Checking a bundled worker's reply before any statement runs.

A reply is accepted whole or not at all. Profile `umf.app.local-postgres/1` keeps its rule of
exactly one effect for a success and none for a refusal. Profile `/2` admits an ordered list of up
to `MAX_EFFECTS` effects (the CONTRACT-900 recipe bound) and a `messages` list."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

MAX_EFFECTS = 256
KINDS = frozenset({"insert", "update", "delete"})
_SHAPES = {
    "insert": {"record", "kind", "values"},
    "update": {"record", "kind", "key", "values"},
    "delete": {"record", "kind", "key"},
}


@dataclass(frozen=True)
class Reply:
    outcome: dict[str, Any]
    effects: tuple[dict[str, Any], ...]
    messages: tuple[dict[str, Any], ...]


def parse_reply(
    raw: object, records: Mapping[str, Mapping[str, Any]], *, multi: bool
) -> Reply:
    """The checked reply, or `ValueError` naming the first rule it breaks."""
    outcome, effects, messages = _members(raw, multi)
    succeeded = outcome["ok"]
    if not succeeded and (effects or messages):
        raise ValueError("a refusal carries effects or messages")
    if multi and len(effects) > MAX_EFFECTS:
        raise ValueError("worker reply exceeds the effect limit")
    if not multi and len(effects) != int(succeeded):
        raise ValueError("unexpected action effect count")
    seen: set[tuple[str, str]] = set()
    for effect in effects:
        identity = _check_effect(effect, records)
        if identity in seen:
            raise ValueError("two effects change the same row")
        seen.add(identity)
    return Reply(outcome, tuple(effects), tuple(messages))


def _members(
    raw: object, multi: bool
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(raw, dict):
        raise ValueError("worker reply is not an object")
    reply = cast(dict[str, Any], raw)
    if reply.keys() != (
        {"outcome", "effects", "messages"} if multi else {"outcome", "effects"}
    ):
        raise ValueError("worker reply has unexpected members")
    outcome, effects = reply["outcome"], reply["effects"]
    messages = reply.get("messages", [])
    if not isinstance(outcome, dict) or not isinstance(outcome.get("ok"), bool):
        raise ValueError("worker did not return a bounded outcome")
    if not isinstance(effects, list) or not isinstance(messages, list):
        raise ValueError("worker effects and messages must be lists")
    return (
        cast(dict[str, Any], outcome),
        cast(list[dict[str, Any]], effects),
        cast(list[dict[str, Any]], messages),
    )


def _check_effect(
    effect: object, records: Mapping[str, Mapping[str, Any]]
) -> tuple[str, str]:
    if not isinstance(effect, dict):
        raise ValueError("worker effect is not an object")
    item = cast(dict[str, Any], effect)
    kind = item.get("kind")
    if kind not in KINDS or item.keys() != _SHAPES[kind]:
        raise ValueError("unsupported worker effect")
    record = records.get(item["record"]) if isinstance(item["record"], str) else None
    if record is None:
        raise ValueError("worker effect names an undeclared record")
    if "values" in item:
        values = item["values"]
        if (
            not isinstance(values, dict)
            or not values
            or not set(values) <= set(record["fields"])
        ):
            raise ValueError("unexpected prepared effect fields")
    key = item["values"].get(record["key"]) if kind == "insert" else item["key"]
    if isinstance(key, bool) or not isinstance(key, str | int):
        raise ValueError("worker effect has no usable key")
    return item["record"], str(key)
