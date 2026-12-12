"""Fixed bounds for one GraphQL request. The numbers are the desk's whole policy."""

from __future__ import annotations

import logging

from starlette.requests import Request

_LOGGER = logging.getLogger("batten.hosting.local.graphql")

MAX_DEPTH = 7
MAX_ALIASES = 8
MAX_COST = 32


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
    """Refuse a document whose depth, alias count or field count exceeds the caps."""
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


def _charge(count: _Count, selection: object) -> None:
    count.cost += 1
    if getattr(selection, "alias", None) is not None:
        count.aliases += 1
    if count.cost > MAX_COST or count.aliases > MAX_ALIASES:
        raise QueryLimit("cost")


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
