"""Fixed bounds for one GraphQL request. The numbers are the desk's whole policy."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

_LOGGER = logging.getLogger("batten.hosting.local.graphql")

MAX_TOKENS = 500
MAX_FIELD_ARGUMENTS = 8
MAX_ARGUMENTS = 16
MAX_VARIABLES = 16
MAX_DEPTH = 7
MAX_ALIASES = 8
MAX_ALIAS_LENGTH = 64
# A step is one field, fragment use or inline fragment.
MAX_STEPS = 32
# A passing mutation fits under this floor. A lower limit stores the change, then reports RESPONSE_TOO_LARGE.
MIN_RESPONSE_BYTES = 4096


class QueryLimit(ValueError):
    """A request exceeded a fixed GraphQL bound."""


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse(
        {"errors": [{"message": code, "extensions": {"code": code}}]},
        status_code=status,
    )


class _Count:
    def __init__(self) -> None:
        self.aliases = 0
        self.steps = 0


async def read_body(request: Request, maximum: int) -> bytes:
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > maximum:
            raise QueryLimit("request too large")
        chunks.extend(chunk)
    return bytes(chunks)


async def _document(
    request: Request, maximum: int
) -> tuple[Mapping[str, object] | None, JSONResponse | None]:
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        return None, _error("INVALID", 415)
    try:
        raw = await read_body(request, maximum)
        body = json.loads(raw)
    except QueryLimit:
        return None, _error("INVALID", 400)
    except (ValueError, RecursionError):
        return None, _error("INVALID", 400)
    if (
        not isinstance(body, dict)
        or not isinstance(body.get("query"), str)
        or not body["query"].strip()
        or set(body) - {"query", "operationName", "variables"}
    ):
        return None, _error("INVALID", 400)
    return body, None


def _variables(
    body: Mapping[str, object],
) -> tuple[dict[str, object] | None, str | None]:
    variables = body.get("variables", {})
    name = body.get("operationName")
    if variables is None:
        variables = {}
    if not isinstance(variables, dict) or (
        name is not None and not isinstance(name, str)
    ):
        return None, None
    return variables, name if isinstance(name, str) else None


def parse(graphql: object, query: str) -> Any:
    """Parse `query`, reading no more than the token limit."""
    try:
        return getattr(graphql, "parse")(query, max_tokens=MAX_TOKENS)
    except getattr(graphql, "GraphQLError") as error:
        # The parser reports its token and nesting limits as syntax errors.
        if "Parsing aborted" in str(getattr(error, "message", "")):
            raise QueryLimit("parse") from error
        raise


def _flat(document: object) -> None:
    """Count arguments and variables, and refuse introspection, in one pass."""
    arguments = variables = 0
    pending = [document]
    while pending:
        node = pending.pop()
        kind = type(node).__name__
        if kind == "FieldNode":
            if len(getattr(node, "arguments") or ()) > MAX_FIELD_ARGUMENTS:
                raise QueryLimit("arguments")
            if _name(node) in {"__schema", "__type"}:
                raise ValueError("introspection is off")
        arguments += kind == "ArgumentNode"
        variables += kind == "VariableDefinitionNode"
        if arguments > MAX_ARGUMENTS or variables > MAX_VARIABLES:
            raise QueryLimit("arguments")
        for key in getattr(node, "keys"):
            child = getattr(node, key)
            items = child if isinstance(child, (list, tuple)) else (child,)
            pending.extend(item for item in items if hasattr(item, "keys"))


def enforce(document: object) -> None:
    """Refuse a document past the caps, a long alias, or a mutation that repeats work."""
    _flat(document)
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
    count.steps += 1
    alias = getattr(selection, "alias", None)
    if alias is not None:
        if len(getattr(alias, "value")) > MAX_ALIAS_LENGTH:
            raise ValueError("invalid query")
        count.aliases += 1
    if count.steps > MAX_STEPS or count.aliases > MAX_ALIASES:
        raise QueryLimit("steps")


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
        raise QueryLimit("steps")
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
    _charge(count, selection)
    kind = type(selection).__name__
    if kind == "FieldNode":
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
    raise QueryLimit("steps")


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
    found = [client_error(error) for error in errors]
    return list({item["message"]: item for item in found}.values())


def client_error(error: object) -> dict[str, object]:
    """No library text reaches the client. A resolver exception stays in the server log."""
    code = "INVALID"
    # Only an error raised while resolving a field has a path.
    if getattr(error, "path", None) is not None:
        original = getattr(error, "original_error", None)
        _LOGGER.error("graphql resolver failed", exc_info=original)
        code = "BUSY"
    return {"message": code, "extensions": {"code": code}}
