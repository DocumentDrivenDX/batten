"""Checking a bundled worker's reply before any statement runs.

A reply is accepted whole or not at all. Profile `umf.app.local-postgres/1` keeps its rule of
exactly one effect for a success and none for a refusal. Profile `/2` admits an ordered list of up
to `MAX_EFFECTS` effects (the CONTRACT-900 recipe bound) and a `messages` list."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from . import _sets

MAX_EFFECTS = 256
MAX_HEADERS = 32
KINDS = frozenset({"insert", "update", "delete"})
SELECTING = frozenset({"set", "assert"})  # profile /2 with `umf.actions.sets/1`
_SHAPES = {
    "insert": {"record", "kind", "values"},
    "update": {"record", "kind", "key", "values"},
    "delete": {"record", "kind", "key"},
}
_SELECTOR = {"record", "kind", "where", "limit"}
_SELECTOR_OPTIONAL = {"id", "expect", "on_limit"}


@dataclass(frozen=True)
class Reply:
    outcome: dict[str, Any]
    effects: tuple[dict[str, Any], ...]
    messages: tuple[dict[str, Any], ...]


def parse_reply(
    raw: object,
    records: Mapping[str, Mapping[str, Any]],
    *,
    multi: bool,
    channels: Collection[str] = (),
    snapshot: bool = False,
) -> Reply:
    """The checked reply, or `ValueError` naming the first rule it breaks. A member of the
    wrong JSON type (a list where a name belongs) is a malformed reply, not a host fault."""
    try:
        return _parse(raw, records, multi, channels, snapshot)
    except (TypeError, KeyError, AttributeError):
        raise ValueError("malformed worker reply") from None


def _parse(
    raw: object,
    records: Mapping[str, Mapping[str, Any]],
    multi: bool,
    channels: Collection[str],
    snapshot: bool,
) -> Reply:
    outcome, effects, messages = _members(raw, multi)
    succeeded = outcome["ok"]
    if not succeeded and (effects or messages):
        raise ValueError("a refusal carries effects or messages")
    if multi and len(effects) + len(messages) > MAX_EFFECTS:
        raise ValueError("worker reply exceeds the effect limit")
    if multi and outcome.keys() & _RESERVED:
        raise ValueError("outcome carries a member the host owns")
    if not multi and not snapshot and len(effects) != int(succeeded):
        raise ValueError("unexpected action effect count")
    _check_effects(effects, records, multi)
    ids: set[str] = set()
    for message in messages:
        ids.add(_check_message(message, channels))
    if len(ids) != len(messages):
        raise ValueError("two messages share an effect id")
    return Reply(outcome, tuple(effects), tuple(messages))


_RESERVED = {"status", "effects", "messages", "step", "failed"}


def _check_effects(
    effects: Sequence[Mapping[str, Any]],
    records: Mapping[str, Mapping[str, Any]],
    multi: bool,
) -> None:
    seen: set[tuple[str, str]] = set()
    for effect in effects:
        identity = _check_effect(effect, records, multi)
        if identity is None:
            continue
        if identity in seen:
            raise ValueError("two effects change the same row")
        seen.add(identity)
    if sum(1 for e in effects if e.get("on_limit") == "step") > 1:
        raise ValueError("one effect at most steps per invocation")
    named = [e["id"] for e in effects if "id" in e]
    if len(set(named)) != len(named):
        raise ValueError("two effects share an id")


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_OPTIONAL = {"headers", "correlation_id"}


def _check_message(message: object, channels: Collection[str]) -> str:
    """One `emit` effect (CONTRACT-913): the worker never chooses message or causation ids."""
    if not isinstance(message, dict):
        raise ValueError("worker message is not an object")
    item = cast(dict[str, Any], message)
    if not {"id", "channel", "payload"} <= item.keys() or not item.keys() <= (
        {"id", "channel", "payload"} | _OPTIONAL
    ):
        raise ValueError("unsupported worker message")
    for name in ("id", "channel"):
        if not isinstance(item[name], str) or not _ID.fullmatch(item[name]):
            raise ValueError("worker message has a malformed identifier")
    if item["channel"] not in channels:
        raise ValueError("worker message names an undeclared channel")
    if not isinstance(item["payload"], dict) or not item["payload"]:
        raise ValueError("worker message has no payload")
    headers = item.get("headers", {})
    if (
        not isinstance(headers, dict)
        or len(headers) > MAX_HEADERS
        or not all(
            isinstance(k, str) and _ID.fullmatch(k) and isinstance(v, str)
            for k, v in headers.items()
        )
    ):
        raise ValueError("worker message has malformed headers")
    correlation = item.get("correlation_id")
    if correlation is not None and not (
        isinstance(correlation, str) and _ID.fullmatch(correlation)
    ):
        raise ValueError("worker message has a malformed correlation id")
    return item["id"]


def _members(
    raw: object, multi: bool
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(raw, dict):
        raise ValueError("worker reply is not an object")
    reply = cast(dict[str, Any], raw)
    required = {"outcome", "effects"}
    if not required <= reply.keys() or not reply.keys() <= (
        required | ({"messages"} if multi else set())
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
    effect: object, records: Mapping[str, Mapping[str, Any]], multi: bool
) -> tuple[str, str] | None:
    """The row an exact-key effect changes, or None for a selector effect."""
    if not isinstance(effect, dict):
        raise ValueError("worker effect is not an object")
    item = cast(dict[str, Any], effect)
    kind = item.get("kind")
    record = (
        records.get(item.get("record")) if isinstance(item.get("record"), str) else None
    )
    if record is None:
        raise ValueError("worker effect names an undeclared record")
    if multi and "id" in item:
        if not isinstance(item["id"], str) or not _ID.fullmatch(item["id"]):
            raise ValueError("worker effect has a malformed id")
        item = {k: v for k, v in item.items() if k != "id"}
    if multi and (kind in SELECTING or (kind == "delete" and "where" in item)):
        _selector(item, record)
        return None
    if kind not in KINDS or item.keys() != _SHAPES[kind]:
        raise ValueError("unsupported worker effect")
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


def _selector(item: dict[str, Any], record: Mapping[str, Any]) -> None:
    required = _SELECTOR | ({"values"} if item["kind"] == "set" else set())
    if not required <= item.keys() or not item.keys() <= required | _SELECTOR_OPTIONAL:
        raise ValueError("unsupported worker effect")
    _sets.check(item, record)
