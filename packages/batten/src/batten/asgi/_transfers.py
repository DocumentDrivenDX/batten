"""Upload and download bytes under a single-use token that an operation issued (CONTRACT-012)."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import AsyncIterable, AsyncIterator, Callable
from dataclasses import replace
from urllib.parse import quote

from batten.contracts import (
    Actor,
    AuditFacts,
    ExecutionScope,
    OperationCall,
    audit_facts,
    audited,
)
from batten.runtime import Host
from batten.storage import (
    Condition,
    ObjectStore,
    StorageError,
    assigned_key,
    new_assigned_id,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from ._denials import IngressDenials
from ._tickets import (
    MemoryTokens,
    TransferLimits,
    TransferStores,
    TransferTicket,
    TransferTokens,
)

TOKEN_HEADER = "x-batten-transfer"
CHUNK_BYTES = 64 << 10
_MEDIA = re.compile(r"[a-z0-9][a-z0-9.+-]{0,63}/[a-z0-9][a-z0-9.+-]{0,127}")
_STATUS = {
    "denied": ("denied", 403),
    "not_found": ("not_found", 404),
    "precondition_failed": ("precondition_failed", 409),
    "path_conflict": ("precondition_failed", 409),
    "invalid_request": ("invalid", 400),
}


async def _capture(
    host: Host,
    actor: Actor,
    operation: str,
    request_id: str,
    status: str,
    upload: bool,
    code: str | None = None,
) -> None:
    facts = replace(audit_facts() or AuditFacts(), code=code)
    with audited(facts):
        async with asyncio.timeout(host.config.timeout_seconds):
            await host.services.observations.capture(
                actor, operation, request_id, status, upload
            )


class Transfers:
    """Issues single-use tokens for uploads and downloads.

    The application gives one instance to its hook and to the host. The hook decides who
    may move which object, and the host serves the bytes. The local host keeps the tokens in
    memory; a Databricks host keeps them in its stores schema, for every instance."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 60.0,
        max_pending: int = 1024,
        max_pending_per_person: int = 32,
    ) -> None:
        self._limits = TransferLimits(ttl_seconds, max_pending, max_pending_per_person)
        self._tokens: TransferTokens = MemoryTokens()
        self._host: Host | None = None

    def bind(self, host: Host, tokens: TransferTokens | None = None) -> None:
        """Called by `transfer_route`: the host whose calls may issue, and its token store."""
        self._host, self._tokens = host, tokens or self._tokens

    async def upload(
        self,
        call: OperationCall,
        *,
        resource: str,
        key: str,
        size_bytes: int,
        media_type: str,
    ) -> str:
        """A token to create `key` with exactly `size_bytes` bytes of `media_type`."""
        return await self._upload(call, resource, key, size_bytes, media_type)

    async def _upload(
        self,
        call: OperationCall,
        resource: str,
        key: str,
        size_bytes: int,
        media_type: str,
        *,
        assigned: bool = False,
    ) -> str:
        if type(size_bytes) is not int or size_bytes < 0:
            raise ValueError("upload size must be a non-negative integer")
        return await self._issue(
            call, resource, key, media_type, size_bytes, assigned=assigned
        )

    async def upload_assigned(
        self,
        call: OperationCall,
        *,
        resource: str,
        size_bytes: int,
        media_type: str,
    ) -> tuple[str, str]:
        """A token to create an object the host names, and the id to ask for it by.

        This works on a store that cannot enforce create-only. The object is in a namespace
        that only the host writes, so knowing the id does not let anyone put one there."""
        object_id = new_assigned_id()
        token = await self._upload(
            call, resource, object_id, size_bytes, media_type, assigned=True
        )
        return token, object_id

    async def download(
        self,
        call: OperationCall,
        *,
        resource: str,
        key: str,
        media_type: str,
        filename: str,
    ) -> str:
        """A token to read `key` once, offered to the browser as `filename`."""
        return await self._download(call, resource, key, media_type, filename)

    async def download_assigned(
        self,
        call: OperationCall,
        *,
        resource: str,
        object_id: str,
        media_type: str,
        filename: str,
    ) -> str:
        """`download`, for the id that `upload_assigned` returned."""
        assigned_key(object_id)  # refuses anything that is not an id
        return await self._download(
            call, resource, object_id, media_type, filename, assigned=True
        )

    async def _download(
        self,
        call: OperationCall,
        resource: str,
        key: str,
        media_type: str,
        filename: str,
        *,
        assigned: bool = False,
    ) -> str:
        if not 0 < len(filename) <= 255 or not filename.isprintable():
            raise ValueError("download filename must be 1-255 printable characters")
        disposition = f"attachment; filename*=UTF-8''{quote(filename, safe='')}"
        return await self._issue(
            call, resource, key, media_type, None, disposition, assigned
        )

    async def _issue(
        self,
        call: OperationCall,
        resource: str,
        key: str,
        media_type: str,
        size_bytes: int | None,
        disposition: str = "",
        assigned: bool = False,
    ) -> str:
        """Record, then keep the token: without the first record there is no token."""
        host, scope, actor = self._host, call.scope, call.actor
        if host is None:
            raise RuntimeError("no host serves these transfers")
        if (
            scope is None
            or actor.kind != "person"
            or actor.session is None
            or scope.principal != actor
            or call.operation not in host.operations
            or not host.scope_active(scope)
        ):
            raise ValueError("a transfer needs a signed-in person's live scoped call")
        if not _MEDIA.fullmatch(media_type):
            raise ValueError("media type must be lowercase type/subtype")
        ticket = TransferTicket(
            actor,
            scope.application,
            call.operation,
            scope.request_id,
            resource,
            key,
            media_type,
            size_bytes,
            disposition,
            assigned,
        )

        async def note(status: str, code: str | None = None) -> None:
            name = f"transfer:issue:{call.operation}"
            await _capture(
                host, actor, name, scope.request_id, status, ticket.upload, code
            )

        await note("started")
        token = secrets.token_urlsafe(32)
        try:
            kept = await self._tokens.add(token, ticket, self._limits)
        except StorageError as error:
            await note("unavailable", error.code)
            raise
        if not kept:
            await note("unavailable", "limit_exceeded")
            raise RuntimeError("too many pending transfers")
        await note("succeeded")
        return token

    async def take(self, token: str) -> TransferTicket | None:
        """Spend the token. One caller gets its ticket, whichever instance it asks."""
        return await self._tokens.take(token) if token else None


async def _exactly(source: AsyncIterable[bytes], size: int) -> AsyncIterator[bytes]:
    """Pass on `source` in bounded parts; refuse a byte too many or too few."""
    seen = 0
    async for part in source:
        seen += len(part)
        if seen > size:
            raise StorageError("invalid_request")
        for offset in range(0, len(part), CHUNK_BYTES):
            yield part[offset : offset + CHUNK_BYTES]
    if seen != size:
        raise StorageError("invalid_request")


def _refusal(status: str, http: int, code: str) -> Response:
    return JSONResponse({"status": status, "code": code}, status_code=http)


class _Endpoint:
    def __init__(
        self,
        transfers: Transfers,
        host: Host,
        person: Callable[[Request], Actor | None],
        stores: Callable[[ExecutionScope], TransferStores],
    ) -> None:
        self._transfers, self._host = transfers, host
        self._person, self._stores = person, stores
        self._denials = IngressDenials.shared(host)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        started = False

        async def sending(message: Message) -> None:
            nonlocal started
            started = True
            await send(message)

        try:
            refused = await self._serve(request, sending)
        except StorageError as error:
            if started:
                raise  # the declared length is now wrong, so the client sees a failure
            status, http = _STATUS.get(error.code, ("unavailable", 503))
            if error.effect == "unknown":
                status, http = "uncertain", 202
            refused = _refusal(status, http, error.code)
        except TimeoutError:
            if started:
                raise
            upload = request.method == "PUT"
            refused = _refusal(
                "uncertain" if upload else "unavailable",
                202 if upload else 503,
                "timeout",
            )
        if refused is not None:
            await refused(scope, receive, send)

    async def _serve(self, request: Request, send: Send) -> Response | None:
        actor = self._person(request)
        if actor is None:
            await self._denials.refuse("no_session")
            return _refusal("denied", 403, "denied")
        sent_for = request.headers.getlist("x-batten-actor")
        if sent_for and sent_for != [actor.subject]:
            await self._denials.refuse("actor_changed", actor)
            return JSONResponse({"status": "actor_changed"}, status_code=409)
        try:
            ticket = await self._transfers.take(request.headers.get(TOKEN_HEADER, ""))
        except StorageError as error:
            return await self._refused(actor, None, "unavailable", 503, error.code)
        if ticket is None or not await self._permitted(actor, ticket, request):
            return await self._refused(actor, ticket, "denied", 403, "transfer_refused")
        sent_type = request.headers.get("content-type", "").split(";")[0].strip()
        if ticket.upload and sent_type.lower() != ticket.media_type:
            return await self._refused(actor, ticket, "invalid", 400, "media_type")
        return await self._transfer(actor, ticket, request, send)

    async def _permitted(
        self, actor: Actor, ticket: TransferTicket, request: Request
    ) -> bool:
        return (
            ticket.actor == actor
            and ticket.application == self._host.config.artifact
            and ticket.upload == (request.method == "PUT")
            and await self._host.services.identity.check(actor, ticket.operation)
        )

    async def _transfer(
        self, actor: Actor, ticket: TransferTicket, request: Request, send: Send
    ) -> Response | None:
        try:
            lease = await self._host.open_scope(
                actor, ticket.request_id, operation=ticket.operation
            )
        except (RuntimeError, ValueError):
            return await self._refused(
                actor, ticket, "unavailable", 503, "limit_exceeded"
            )
        try:
            remaining = lease.deadline_monotonic - self._host.services.monotonic()
            async with asyncio.timeout(remaining):
                if not await self._audit(actor, ticket, "started"):
                    return _refusal("unavailable", 503, "capture_unavailable")
                store, condition = self._stores(lease).open(
                    ticket.resource, ticket.assigned
                )
                try:
                    await self._move(ticket, store, condition, request, send)
                finally:
                    await store.aclose()
        finally:
            await self._host.close_scope(lease)
        return None

    async def _move(
        self,
        ticket: TransferTicket,
        store: ObjectStore,
        condition: Condition,
        request: Request,
        send: Send,
    ) -> None:
        key = assigned_key(ticket.key) if ticket.assigned else ticket.key
        if ticket.size_bytes is not None:
            body = _exactly(request.stream(), ticket.size_bytes)
            await store.write(key, body, condition=condition)
            done = JSONResponse({
                "status": "succeeded",
                "size_bytes": ticket.size_bytes,
            })
            await done(request.scope, request.receive, send)
            return
        async with store.open_read(key) as read:
            headers = {
                "content-type": ticket.media_type,
                "content-length": str(read.selection.length),
                "content-disposition": ticket.disposition,
                "cache-control": "no-store",
                "x-content-type-options": "nosniff",
            }
            response = StreamingResponse(read, headers=headers)
            await response(request.scope, request.receive, send)

    async def _refused(
        self,
        actor: Actor,
        ticket: TransferTicket | None,
        status: str,
        http: int,
        code: str,
    ) -> Response:
        if not await self._audit(actor, ticket, status, code):
            return _refusal("unavailable", 503, "capture_unavailable")
        return _refusal(status, http, code)

    async def _audit(
        self,
        actor: Actor,
        ticket: TransferTicket | None,
        status: str,
        code: str | None = None,
    ) -> bool:
        """The admission frame; the storage frames of the same request id say how it ended."""
        try:
            await _capture(
                self._host,
                actor,
                f"transfer:{ticket.operation if ticket else 'unknown'}",
                ticket.request_id if ticket else secrets.token_hex(16),
                status,
                bool(ticket and ticket.upload),
                code,
            )
        except Exception:
            return False
        return True


def transfer_route(
    transfers: Transfers,
    host: Host,
    person: Callable[[Request], Actor | None],
    stores: Callable[[ExecutionScope], TransferStores],
    *,
    path: str = "/api/transfers",
    tokens: TransferTokens | None = None,
) -> Route:
    """`PUT` uploads and `POST` downloads; the token is a header, so it stays out of URLs,
    access logs and referrers. `person` names who sent a request the host has let in.
    `tokens` keeps the pending tokens, in memory when it is absent."""
    transfers.bind(host, tokens)
    return Route(
        path, _Endpoint(transfers, host, person, stores), methods=["PUT", "POST"]
    )
