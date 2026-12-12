"""Fixed bounds for one GraphQL request. The numbers are the desk's whole policy."""

from __future__ import annotations

import logging

from starlette.requests import Request

_LOGGER = logging.getLogger("batten.hosting.local.graphql")

MAX_DEPTH = 7
MAX_ALIASES = 8
MAX_ALIAS_LENGTH = 64
MAX_COST = 32
# A passing mutation fits under this floor. A lower limit stores the change, then reports RESPONSE_TOO_LARGE.
MIN_RESPONSE_BYTES = 4096


class QueryLimit(ValueError):
    """A request exceeded a fixed GraphQL bound."""


class _Count:
    def __init__(self) -> None:
        self.aliases = 0
        self.cost = 0


async def read_body(request: Request, maximum: int) -> bytes:
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > maximum:
            raise QueryLimit("request too large")
        chunks.extend(chunk)
    return bytes(chunks)


def enforce(document: object) -> None:
    """Refuse a document past the caps, a long alias, or a mutation that repeats work."""
    count = _Count()
    fragments = {
        _name(node): node
        for node in getattr(document, "definitions")
        if type(node).__name__ == "FragmentDefinitionNode"
    }
    for node in getattr(document, "definitions"):
        if type(node).__name__ == "OperationDefinitionNode":
            _walk(
                getattr(node, "selection_set", None), 1, frozenset(), count, fragments
            )
            _bound_mutation(node, fragments)


def _charge(count: _Count, selection: object) -> None:
    count.cost += 1
    alias = getattr(selection, "alias", None)
    if alias is not None:
        if len(getattr(alias, "value")) > MAX_ALIAS_LENGTH:
            raise ValueError("invalid query")
        count.aliases += 1
    if count.cost > MAX_COST or count.aliases > MAX_ALIASES:
        raise QueryLimit("cost")


def _bound_mutation(node: object, fragments: dict[str, object]) -> None:
    if getattr(getattr(node, "operation", None), "value", None) != "mutation":
        return
    selection = getattr(node, "selection_set", None)
    if len(_names(selection, fragments, frozenset())) > 1:
        raise ValueError("invalid query")
    _once(selection, fragments, frozenset())


def _names(
    selection_set: object, fragments: dict[str, object], stack: frozenset[str]
) -> list[str]:
    if selection_set is None:
        return []
    names: list[str] = []
    for selection in getattr(selection_set, "selections"):
        names.extend(_entry(selection, fragments, stack))
    return names


def _entry(
    selection: object, fragments: dict[str, object], stack: frozenset[str]
) -> list[str]:
    kind = type(selection).__name__
    if kind == "FieldNode":
        return [_name(selection)]
    if kind == "InlineFragmentNode":
        return _names(getattr(selection, "selection_set", None), fragments, stack)
    if kind != "FragmentSpreadNode":
        raise QueryLimit("cost")
    spread = _name(selection)
    if spread in stack:
        raise QueryLimit("depth")
    fragment = fragments.get(spread)
    if fragment is None:
        return []
    return _names(getattr(fragment, "selection_set", None), fragments, stack | {spread})


def _once(
    selection_set: object, fragments: dict[str, object], stack: frozenset[str]
) -> None:
    if selection_set is None:
        return
    names = _names(selection_set, fragments, stack)
    if len(names) != len(set(names)):
        raise ValueError("invalid query")
    for selection in getattr(selection_set, "selections"):
        _deeper(selection, fragments, stack)


def _deeper(
    selection: object, fragments: dict[str, object], stack: frozenset[str]
) -> None:
    kind = type(selection).__name__
    if kind == "FieldNode":
        _once(getattr(selection, "selection_set", None), fragments, stack)
        return
    if kind == "InlineFragmentNode":
        _once(getattr(selection, "selection_set", None), fragments, stack)
        return
    if kind != "FragmentSpreadNode":
        return
    spread = _name(selection)
    if spread in stack:
        raise QueryLimit("depth")
    fragment = fragments.get(spread)
    if fragment is not None:
        _once(getattr(fragment, "selection_set", None), fragments, stack | {spread})


def _walk(
    selection_set: object,
    depth: int,
    stack: frozenset[str],
    count: _Count,
    fragments: dict[str, object],
) -> None:
    if selection_set is None:
        return
    if depth > MAX_DEPTH:
        raise QueryLimit("depth")
    for selection in getattr(selection_set, "selections"):
        _one(selection, depth, stack, count, fragments)


def _one(
    selection: object,
    depth: int,
    stack: frozenset[str],
    count: _Count,
    fragments: dict[str, object],
) -> None:
    kind = type(selection).__name__
    if kind == "FieldNode":
        _charge(count, selection)
        _walk(
            getattr(selection, "selection_set", None),
            depth + 1,
            stack,
            count,
            fragments,
        )
        return
    if kind == "InlineFragmentNode":
        _walk(getattr(selection, "selection_set", None), depth, stack, count, fragments)
        return
    if kind == "FragmentSpreadNode":
        _follow(selection, depth, stack, count, fragments)
        return
    raise QueryLimit("cost")


def _follow(
    selection: object,
    depth: int,
    stack: frozenset[str],
    count: _Count,
    fragments: dict[str, object],
) -> None:
    name = _name(selection)
    if name in stack:
        raise QueryLimit("depth")
    fragment = fragments.get(name)
    if fragment is not None:
        _walk(
            getattr(fragment, "selection_set", None),
            depth,
            stack | {name},
            count,
            fragments,
        )


def _name(node: object) -> str:
    return str(getattr(getattr(node, "name"), "value"))


def query_errors(errors: object, refusal: object) -> list[dict[str, object]]:
    """A host refusal is the only error. The null-field follow-on is not a second code."""
    if refusal is not None:
        code = getattr(refusal, "code", "BUSY")
        text = code if isinstance(code, str) and code else "BUSY"
        return [{"message": text, "extensions": {"code": text}}]
    if not isinstance(errors, list):
        return []
    return [client_error(error) for error in errors]


def client_error(error: object) -> dict[str, object]:
    """A resolver exception stays in the server log. The client gets a fixed code."""
    original = getattr(error, "original_error", None)
    if isinstance(original, BaseException):
        _LOGGER.error("graphql resolver failed", exc_info=original)
        return {"message": "BUSY", "extensions": {"code": "BUSY"}}
    message = getattr(error, "message", "")
    text = message if isinstance(message, str) and message else "BUSY"
    return {"message": text}
