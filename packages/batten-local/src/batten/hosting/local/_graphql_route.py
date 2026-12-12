"""Mount Lintel for one application. Missing optional imports leave the host without the route."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Protocol, cast

from batten.contracts import Actor, SelectedRequestError
from batten.hosting.local.graphql import (
    GraphqlExposure,
    GraphqlOperation,
    _checked_schema,
    _field_name,
)
from batten.runtime import Host
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ._exact_route import _ExactRoute, route_path
from ._graphql_guard import QueryLimit, enforce, parse, query_errors, read_body

_CHANGES = "batten.graphql.changes"  # keys of changes that may be saved


class SessionResolver(Protocol):
    def resolve(self, cookie: str | None) -> Actor | None: ...


class QueryContext:
    def __init__(self, by_host: Mapping[str, object], record: object, key_id: str):
        self.session: object = None
        self.changes: list[str] = []
        self.by_host, self.record, self.key_id = by_host, record, key_id
        self.refusal: object = None


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse(
        {"errors": [{"message": code, "extensions": {"code": code}}]},
        status_code=status,
    )


def project(node: object) -> dict[str, str]:
    shown: dict[str, str] = {}
    for ref, item in getattr(node, "fields").items():
        if not isinstance(item, Mapping):
            continue
        text = item.get("string")
        if isinstance(text, str):
            shown[_field_name(ref.element)] = text
    return shown


def _fail(info: object, error: BaseException) -> None:
    context = getattr(info, "context")
    context.refusal = context.refusal or error


async def resolve_request(_parent: object, info: object, id: str) -> object:
    from lintel.ports import ExecutionError, NodeKey

    context = getattr(info, "context")
    if context.refusal is not None:
        return None
    spec = context.by_host["get"]
    key = NodeKey(context.record, context.key_id, ({"string": id},))
    try:
        found = await context.session.get_many(spec.ref, (key,), spec.fields)
    except ExecutionError as error:
        _fail(info, error)
        return None
    return None if found[0] is None else project(found[0])


async def resolve_requests(
    _parent: object, info: object, first: int, after: str | None = None
) -> object:
    from lintel.ports import ExecutionError

    context = getattr(info, "context")
    if context.refusal is not None:
        return None
    spec = context.by_host["list"]
    try:
        page = await context.session.connection(spec.ref, {}, first, after, spec.fields)
    except ExecutionError as error:
        _fail(info, error)
        return None
    edges = [{"node": project(edge.node)} for edge in page.edges]
    end = page.edges[-1].cursor if page.has_next_page and page.edges else None
    return {
        "edges": edges,
        "pageInfo": {"hasNextPage": page.has_next_page, "endCursor": end},
    }


async def _command(
    info: object, host_operation: str, arguments: Mapping[str, object], key: str
) -> object:
    from lintel.ports import ExecutionError

    context = getattr(info, "context")
    if context.refusal is not None:
        return None
    spec = context.by_host[host_operation]
    context.changes.append(key)
    try:
        result = await context.session.invoke(spec.ref, arguments, key, None)
    except ExecutionError as error:
        if error.code != "BUSY":  # a definite refusal: nothing was saved
            context.changes.clear()
        _fail(info, error)
        return None
    return {
        "status": result.status,
        "invocationKey": result.invocation_key,
        "durability": result.durability,
    }


async def resolve_submit(
    _parent: object, info: object, title: str, invocationKey: str
) -> object:
    return await _command(info, "submit", {"title": {"string": title}}, invocationKey)


async def resolve_edit(
    _parent: object,
    info: object,
    id: str,
    title: str,
    revision: str,
    invocationKey: str,
) -> object:
    arguments = {
        "id": {"string": id},
        "title": {"string": title},
        "revision": {"string": revision},
    }
    return await _command(info, "edit", arguments, invocationKey)


async def resolve_decide(
    _parent: object,
    info: object,
    id: str,
    revision: str,
    decision: str,
    invocationKey: str,
) -> object:
    arguments = {
        "id": {"string": id},
        "revision": {"string": revision},
        "decision": {"string": decision},
    }
    return await _command(info, "decide", arguments, invocationKey)


def _schema(graphql: object, exposure: GraphqlExposure) -> object:
    schema = _checked_schema(graphql, exposure)
    schema.query_type.fields["request"].resolve = resolve_request
    schema.query_type.fields["requests"].resolve = resolve_requests
    mutations = schema.mutation_type.fields
    mutations["submitRequest"].resolve = resolve_submit
    mutations["editRequest"].resolve = resolve_edit
    mutations["decideRequest"].resolve = resolve_decide
    return schema


def _kind(graphql: object, query: str, name: object) -> str:
    document = parse(graphql, query)
    nodes = getattr(graphql, "language").ast
    operations = [
        node
        for node in document.definitions
        if isinstance(node, nodes.OperationDefinitionNode)
    ]
    if not operations or (len(operations) != 1 and not isinstance(name, str)):
        raise ValueError("operation name required")
    chosen = operations[0]
    if isinstance(name, str):
        chosen = next(
            node
            for node in operations
            if node.name is not None and node.name.value == name
        )
    if chosen.operation not in {
        nodes.OperationType.MUTATION,
        nodes.OperationType.QUERY,
    }:
        raise ValueError("unsupported operation")
    enforce(document)
    return "mutation" if chosen.operation == nodes.OperationType.MUTATION else "query"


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


def _fn(value: object) -> Callable[..., object]:
    return cast(Callable[..., object], value)


def _native_kind(operation: GraphqlOperation) -> str:
    kind = "insert" if operation.host_operation == "submit" else "update"
    return "query" if not operation.mutation else kind


def _adapter(host: Host, exposure: GraphqlExposure, symbols: tuple[object, ...]):
    exposure_config = _fn(symbols[1])
    exposure_operation = _fn(symbols[2])
    execution_type = _fn(symbols[3])
    element_ref = _fn(symbols[5])
    operation_ref = _fn(symbols[7])
    native_table = _fn(symbols[8])
    record = element_ref(exposure.record_module, exposure.record_name)
    fields = tuple(
        element_ref(exposure.record_module, name) for name in exposure.fields
    )
    operations = tuple(
        exposure_operation(
            operation_ref(item.module, item.operation, "table"),
            item.host_operation,
            item.selection_kinds,
            record,
            exposure.key_id,
            fields,
            ("string",),
            tuple((field, "string") for field in fields),
        )
        for item in exposure.operations
    )
    config = exposure_config(
        host.config.artifact,
        exposure.api_digest,
        exposure.source_digest,
        operations,
        {},
    )
    native = native_table(
        exposure.record_module,
        exposure.source_digest,
        tuple((item.operation, _native_kind(item)) for item in exposure.operations),
    )
    built = {
        item.host_operation: operation
        for item, operation in zip(exposure.operations, operations, strict=True)
    }
    return execution_type(host, config, native), record, built


def _load() -> tuple[object, ...]:
    import graphql
    from batten.lintel import ExposureConfig, ExposureOperation, LintelExecution
    from batten.lintel.asgi import HostScopeIngress
    from lintel.ports import ElementRef, ExecutionError, OperationRef

    from ._graphql_native import native_table

    return (
        graphql,
        ExposureConfig,
        ExposureOperation,
        LintelExecution,
        HostScopeIngress,
        ElementRef,
        ExecutionError,
        OperationRef,
        native_table,
    )


def _endpoint(
    host: Host,
    identities: SessionResolver,
    exposure: GraphqlExposure,
    maximum: int,
    symbols: tuple[object, ...],
) -> ASGIApp:
    graphql = symbols[0]
    execution_error = cast(type[BaseException], symbols[6])
    execution, record, by_host = _adapter(host, exposure, symbols)
    schema = _schema(graphql, exposure)

    async def resolve_actor(request: Request) -> Actor | None:
        return identities.resolve(request.cookies.get("batten_local"))

    ingress = _fn(symbols[4])(
        host,
        api_digest=exposure.api_digest,
        resolve_actor=resolve_actor,
        max_response_bytes=maximum,
    )

    async def endpoint(scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            return await _error("INVALID", 404)(scope, receive, send)
        path = route_path(scope)
        if scope.get("method") != "POST" or path not in {"", "/"}:
            status = 404 if path not in {"", "/"} else 405
            return await _error("INVALID", status)(scope, receive, send)
        request = Request(scope, receive)
        if (
            (expected := request.headers.get("x-batten-actor"))
            and (actor := identities.resolve(request.cookies.get("batten_local")))
            and actor.subject != expected
        ):
            return await _error("ACTOR_CHANGED", 409)(scope, receive, send)
        response = await _answer(
            request,
            ingress,
            execution,
            schema,
            graphql,
            execution_error,
            exposure,
            record,
            by_host,
            maximum,
        )
        await response(scope, receive, send)

    return cast(ASGIApp, getattr(ingress, "wrap")(endpoint))


async def _answer(
    request: Request,
    ingress: object,
    execution: object,
    schema: object,
    graphql: object,
    execution_error: type[BaseException],
    exposure: GraphqlExposure,
    record: object,
    by_host: Mapping[str, object],
    maximum: int,
) -> JSONResponse:
    if request.headers.get("x-lintel-api") != exposure.api_digest:
        return _error("API_MISMATCH", 412)
    body, problem = await _document(request, maximum)
    variables, name = _variables(body) if body is not None else (None, None)
    if problem is not None or body is None or variables is None:
        return problem or _error("INVALID", 400)
    try:
        scope = await getattr(ingress, "resolve_context")(request, exposure.api_digest)
        kind = _kind(graphql, str(body["query"]), body.get("operationName"))
    except QueryLimit:
        return _error("LIMIT", 400)
    except execution_error as error:
        return _error(getattr(error, "code", "BUSY"), 403)
    except (ValueError, StopIteration, getattr(graphql, "GraphQLError")):
        return _error("INVALID", 400)
    return await _execute(
        getattr(ingress, "host"),
        execution,
        schema,
        graphql,
        scope._replace(kind=kind),
        body,
        variables,
        name,
        record,
        by_host,
        exposure.key_id,
        request.scope[_CHANGES],
    )


async def _query(
    execution: object,
    schema: object,
    graphql: object,
    scope: object,
    body: Mapping[str, object],
    variables: dict[str, object],
    name: str | None,
    context: QueryContext,
) -> JSONResponse:
    from lintel.ports import ExecutionError

    try:
        async with getattr(execution, "session")(scope) as session:
            context.session = session
            result = await getattr(graphql, "graphql")(
                schema,
                body["query"],
                context_value=context,
                variable_values=variables,
                operation_name=name,
            )
    except ExecutionError as error:
        return _error(error.code, 403)
    errors = query_errors(result.errors, context.refusal)
    if errors:
        return JSONResponse({"data": None, "errors": errors})
    return JSONResponse({"data": result.data})


async def _execute(
    host: Host,
    execution: object,
    schema: object,
    graphql: object,
    scope: object,
    body: Mapping[str, object],
    variables: dict[str, object],
    name: str | None,
    record: object,
    by_host: Mapping[str, object],
    key_id: str,
    changes: list[str],
) -> JSONResponse:
    context = QueryContext(by_host, record, key_id)
    context.changes = changes
    response: JSONResponse | None = None
    try:
        async with host.open_selected_session(
            getattr(scope, "authority"), consistency="request-snapshot-1"
        ):
            response = await _query(
                execution, schema, graphql, scope, body, variables, name, context
            )
    except SelectedRequestError:
        if response is None:
            return _error("BUSY", 503)
    return response if response is not None else _error("BUSY", 503)


def _last_check(app: ASGIApp, identities: SessionResolver) -> ASGIApp:
    async def checked(scope: Scope, receive: Receive, send: Send) -> None:
        cookie = Request(scope).cookies.get("batten_local")
        actor = identities.resolve(cookie)
        changes: list[str] = []
        ended = False

        async def last(message: Message) -> None:
            nonlocal ended
            if message["type"] == "http.response.start" and not changes:
                ended = identities.resolve(cookie) != actor
                if ended:
                    await _error("DENIED", 401)(scope, receive, send)
            if not ended:
                await send(message)

        await app({**scope, _CHANGES: changes}, receive, last)

    return checked


def graphql_routes(
    host: Host,
    identities: SessionResolver,
    exposure: GraphqlExposure | None,
    max_response_bytes: int,
) -> tuple[BaseRoute, ...]:
    if exposure is None:
        return ()
    try:
        symbols = _load()
    except ImportError:
        return ()
    mounted = _endpoint(host, identities, exposure, max_response_bytes, symbols)
    return (_ExactRoute("/api/graphql", app=_last_check(mounted, identities)),)
