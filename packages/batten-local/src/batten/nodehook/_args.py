"""Typed reads of a capability message's `args`; a wrong shape is `invalid_request`."""

from __future__ import annotations

from collections.abc import Mapping

from ._wire import Refused

Args = Mapping[str, object]


def fields(args: object, required: frozenset[str], optional: frozenset[str]) -> Args:
    if not isinstance(args, dict):
        raise Refused("invalid_request")
    names = set(args)
    if not required <= names <= required | optional:
        raise Refused("invalid_request")
    return args


def text(args: Args, name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str):
        raise Refused("invalid_request")
    return value


def optional_text(args: Args, name: str, default: str | None = None) -> str | None:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, str):
        raise Refused("invalid_request")
    return value


def integer(args: Args, name: str, default: int | None = None) -> int:
    value = args.get(name)
    if value is None and default is not None:
        return default
    if type(value) is not int:
        raise Refused("invalid_request")
    return value


def optional_integer(args: Args, name: str) -> int | None:
    return None if args.get(name) is None else integer(args, name)


def flag(args: Args, name: str) -> bool:
    value = args.get(name, False)
    if type(value) is not bool:
        raise Refused("invalid_request")
    return value


def strings(args: Args, name: str) -> dict[str, str] | None:
    """An optional object whose values are all strings (query or headers)."""
    value = args.get(name)
    if value is None:
        return None
    if not isinstance(value, dict) or not all(
        isinstance(item, str) for item in value.values()
    ):
        raise Refused("invalid_request")
    return {str(key): str(item) for key, item in value.items()}


def mapping(args: Args, name: str) -> dict[str, object]:
    value = args.get(name)
    if not isinstance(value, dict):
        raise Refused("invalid_request")
    return {str(key): item for key, item in value.items()}
