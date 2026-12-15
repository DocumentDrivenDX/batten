"""Upload and download bytes under a single-use token that an operation issued (CONTRACT-012)."""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable
from dataclasses import dataclass, replace
from urllib.parse import quote

from batten.contracts import (
    Actor,
    ArtifactRef,
    AuditFacts,
    ExecutionScope,
    OperationCall,
    audit_facts,
    audited,
)
from batten.runtime import Host
from batten.storage import Absent, ObjectStore, StorageContext, StorageError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from ._denials import IngressDenials
from ._ports import LocalSessions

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


@dataclass(frozen=True)
class _Ticket:
    actor: Actor
    application: ArtifactRef
    operation: str
    request_id: str
    expires: float
    resource: str
    key: str
    media_type: str
    size_bytes: int | None  # set for an upload
    disposition: str = ""

    @property
    def upload(self) -> bool:
        return self.size_bytes is not None


class Transfers:
    """Pending single-use tokens, in memory: a restart drops them all.

    The application gives one instance to its hook and to the host. The hook decides who
    may move which object, and the host serves the bytes."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 60.0,
        max_pending: int = 1024,
        max_pending_per_person: int = 32,
    ) -> None:
        if not 0 < ttl_seconds <= 3600 or min(max_pending, max_pending_per_person) < 1:
            raise ValueError("positive bounded transfer limits required")
        self._ttl, self._total, self._each = (
            ttl_seconds,
            max_pending,
            max_pending_per_person,
        )
        self._tickets: dict[str, _Ticket] = {}

    def upload(
        self,
        call: OperationCall,
        *,
        resource: str,
        key: str,
        size_bytes: int,
        media_type: str,
    ) -> str:
        """A token to create `key` with exactly `size_bytes` bytes of `media_type`."""
        if type(size_bytes) is not int or size_bytes < 0:
            raise ValueError("upload size must be a non-negative integer")
        return self._issue(call, resource, key, media_type, size_bytes)

    def download(
        self,
        call: OperationCall,
        *,
        resource: str,
        key: str,
        media_type: str,
        filename: str,
    ) -> str:
        """A token to read `key` once, offered to the browser as `filename`."""
        if not 0 < len(filename) <= 255 or not filename.isprintable():
            raise ValueError("download filename must be 1-255 printable characters")
        disposition = f"attachment; filename*=UTF-8''{quote(filename, safe='')}"
        return self._issue(call, resource, key, media_type, None, disposition)

    def _issue(
        self,
        call: OperationCall,
        resource: str,
        key: str,
        media_type: str,
        size_bytes: int | None,
        disposition: str = "",
    ) -> str:
        scope, actor = call.scope, call.actor
        if scope is None or actor.kind != "person" or actor.session is None:
            raise ValueError("a transfer needs a signed-in person's scoped call")
        if not _MEDIA.fullmatch(media_type):
            raise ValueError("media type must be lowercase type/subtype")
        now = time.monotonic()
        self._tickets = {t: v for t, v in self._tickets.items() if v.expires > now}
        mine = sum(v.actor.subject == actor.subject for v in self._tickets.values())
        if len(self._tickets) >= self._total or mine >= self._each:
            raise RuntimeError("too many pending transfers")
        token = secrets.token_urlsafe(32)
        self._tickets[token] = _Ticket(
            actor,
            scope.application,
            call.operation,
            scope.request_id,
            now + self._ttl,
            resource,
            key,
            media_type,
            size_bytes,
            disposition,
        )
        return token

    def take(self, token: str) -> _Ticket | None:
        """Remove the token before anything awaits, so two requests never share one."""
        ticket = self._tickets.pop(token, None)
        return ticket if ticket and ticket.expires > time.monotonic() else None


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
        sessions: LocalSessions,
        stores: Callable[[ExecutionScope], StorageContext],
    ) -> None:
        self._transfers, self._host = transfers, host
        self._sessions, self._stores = sessions, stores
        self._denials = IngressDenials(host.services.observations)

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
        actor = self._sessions.resolve(request.cookies.get("batten_local"))
        if actor is None:
            await self._denials.refuse("no_session")
            return _refusal("denied", 403, "denied")
        sent_for = request.headers.getlist("x-batten-actor")
        if sent_for and sent_for != [actor.subject]:
            await self._denials.refuse("actor_changed", actor)
            return JSONResponse({"status": "actor_changed"}, status_code=409)
        ticket = self._transfers.take(request.headers.get(TOKEN_HEADER, ""))
        if ticket is None or not await self._permitted(actor, ticket, request):
            return await self._refused(actor, ticket, "denied", 403, "transfer_refused")
        sent_type = request.headers.get("content-type", "").split(";")[0].strip()
        if ticket.upload and sent_type.lower() != ticket.media_type:
            return await self._refused(actor, ticket, "invalid", 400, "media_type")
        return await self._transfer(actor, ticket, request, send)

    async def _permitted(self, actor: Actor, ticket: _Ticket, request: Request) -> bool:
        return (
            ticket.actor == actor
            and ticket.application == self._host.config.artifact
            and ticket.upload == (request.method == "PUT")
            and await self._host.services.identity.check(actor, ticket.operation)
        )

    async def _transfer(
        self, actor: Actor, ticket: _Ticket, request: Request, send: Send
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
                store = self._stores(lease).storage(ticket.resource)
                try:
                    await self._move(ticket, store, request, send)
                finally:
                    await store.aclose()
        finally:
            await self._host.close_scope(lease)
        return None

    async def _move(
        self, ticket: _Ticket, store: ObjectStore, request: Request, send: Send
    ) -> None:
        if ticket.size_bytes is not None:
            body = _exactly(request.stream(), ticket.size_bytes)
            await store.write(ticket.key, body, condition=Absent())
            done = JSONResponse({
                "status": "succeeded",
                "size_bytes": ticket.size_bytes,
            })
            await done(request.scope, request.receive, send)
            return
        async with store.open_read(ticket.key) as read:
            headers = {
                "content-type": ticket.media_type,
                "content-length": str(read.selection.length),
                "content-disposition": ticket.disposition,
            }
            response = StreamingResponse(read, headers=headers)
            await response(request.scope, request.receive, send)

    async def _refused(
        self, actor: Actor, ticket: _Ticket | None, status: str, http: int, code: str
    ) -> Response:
        if not await self._audit(actor, ticket, status, code):
            return _refusal("unavailable", 503, "capture_unavailable")
        return _refusal(status, http, code)

    async def _audit(
        self,
        actor: Actor,
        ticket: _Ticket | None,
        status: str,
        code: str | None = None,
    ) -> bool:
        """The admission frame; the storage frames of the same request id say how it ended."""
        try:
            facts = replace(audit_facts() or AuditFacts(), code=code)
            with audited(facts):
                async with asyncio.timeout(self._host.config.timeout_seconds):
                    await self._host.services.observations.capture(
                        actor,
                        f"transfer:{ticket.operation if ticket else 'unknown'}",
                        ticket.request_id if ticket else secrets.token_hex(16),
                        status,
                        bool(ticket and ticket.upload),
                    )
        except Exception:
            return False
        return True


def transfer_route(
    transfers: Transfers,
    host: Host,
    sessions: LocalSessions,
    stores: Callable[[ExecutionScope], StorageContext],
) -> Route:
    """`PUT /api/transfers` uploads and `POST /api/transfers` downloads; the token is a
    header, so it stays out of URLs, access logs and referrers."""
    return Route(
        "/api/transfers",
        _Endpoint(transfers, host, sessions, stores),
        methods=["PUT", "POST"],
    )
