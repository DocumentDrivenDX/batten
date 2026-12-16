"""An application's own server calling its host as a companion (SD-023).

The release declares each companion and the operations it may call, in `capabilities.json`
(`companions: [{id, operations}]`). The operator binds a declared companion to a Unix domain
socket (`companions: [{id, socket}]`). At each start the host makes a 256-bit token for each
bound companion, writes it to `<socket directory>/<id>.token` (mode 0600, in a 0700
directory), and keeps only its hash. On the socket it serves `POST /api/operations/<operation>`
and nothing else, to a request that carries `authorization: Bearer <token>` and no
`x-forwarded-*` header. The Apps proxy, and anything outside the container, reaches only the
public port.

Every host serves companions through this module; each host says who the companion is
(`actor`) and how an operation is answered on its public route (`dispatch`)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import os
import re
import secrets
import socket
import stat
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Generator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import unquote

import uvicorn
from batten.contracts import Actor
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

COMPANION_ID = re.compile(r"[a-z][a-z0-9-]{0,62}")
OPERATION_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
ROUTE = re.compile(r"/api/operations/([^/]+)")
# A Unix socket path fits in `sun_path`: 104 bytes on macOS, 108 on Linux, with its NUL.
MAX_SOCKET_BYTES = 100
SNAPSHOT = "snapshot"

Dispatch = Callable[[Request, Actor], Awaitable[Response]]
Refuse = Callable[[str, Actor | None], Awaitable[None]]


@dataclass(frozen=True)
class Companion:
    """A declared companion, and the socket the operator bound it to."""

    id: str
    operations: frozenset[str]
    socket: Path

    @property
    def principal(self) -> str:
        return f"companion:{self.id}"

    @property
    def token_file(self) -> Path:
        return self.socket.parent / f"{self.id}.token"


def declared_companions(settings: dict[str, object]) -> dict[str, frozenset[str]]:
    """Remove `companions` from a release's declared settings and read it: each companion's
    id and the operations it may call, by id."""
    value = settings.pop("companions", [])
    invalid = ValueError("capabilities.json declares invalid companions")
    if not isinstance(value, list):
        raise invalid
    found: dict[str, frozenset[str]] = {}
    for item in cast(list[object], value):
        if not isinstance(item, dict) or set(item) != {"id", "operations"}:
            raise invalid
        entry = cast(dict[str, object], item)
        name, operations = entry["id"], entry["operations"]
        if (
            not isinstance(name, str)
            or COMPANION_ID.fullmatch(name) is None
            or name in found
            or not isinstance(operations, list)
            or not operations
        ):
            raise invalid
        named = cast(list[object], operations)
        if any(
            not isinstance(o, str) or OPERATION_NAME.fullmatch(o) is None for o in named
        ) or len(set(cast(list[str], named))) != len(named):
            raise invalid
        found[name] = frozenset(cast(list[str], named))
    return found


def check_operations(
    declared: Mapping[str, frozenset[str]], operations: Collection[str]
) -> None:
    """Each companion names only operations the release has (and the snapshot)."""
    known = {*operations, SNAPSHOT}
    for name, listed in sorted(declared.items()):
        unknown = sorted(listed - known)
        if unknown:
            raise ValueError(
                f"companion {name} names operations the release does not declare: "
                + ", ".join(unknown)
            )


def bind_companions(
    declared: Mapping[str, frozenset[str]], bindings: object
) -> tuple[Companion, ...]:
    """The operator's bindings, `[{id, socket}]`. A binding the release does not declare
    refuses start; a declared companion left unbound is not served."""
    if not isinstance(bindings, list):
        raise ValueError("invalid companion bindings")
    bound: list[Companion] = []
    for item in cast(list[object], bindings):
        if not isinstance(item, dict) or set(item) != {"id", "socket"}:
            raise ValueError("invalid companion binding")
        entry = cast(dict[str, object], item)
        name, path = entry["id"], entry["socket"]
        if not isinstance(name, str) or name not in declared:
            raise ValueError(f"the release declares no companion {name}")
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or "\0" in path
            or len(path.encode()) > MAX_SOCKET_BYTES
            or Path(path).name in {"", ".", ".."}
        ):
            raise ValueError(
                f"companion {name} needs an absolute socket path of at most "
                f"{MAX_SOCKET_BYTES} bytes"
            )
        if any(c.id == name or c.socket == Path(path) for c in bound):
            raise ValueError(f"companion {name} is bound twice, or shares a socket")
        bound.append(Companion(name, declared[name], Path(path)))
    return tuple(bound)


def companions_of(
    declared: Mapping[str, frozenset[str]], given: Sequence[str]
) -> tuple[Companion, ...]:
    """`--companion ID=SOCKET` options, as bindings."""
    pairs = [item.partition("=") for item in given]
    if any(not sep for _, sep, _ in pairs):
        raise ValueError("--companion takes ID=SOCKET")
    return bind_companions(
        declared, [{"id": name, "socket": path} for name, _, path in pairs]
    )


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _private_directory(path: Path) -> None:
    """The socket's directory, made 0700 and owned by the host's user, or refused."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    found = path.lstat()
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid():
        raise ValueError(f"companion socket directory {path} is not the host's own")
    os.chmod(path, 0o700)


def _write_private(path: Path, text: str) -> None:
    """Write `text` to `path`, mode 0600, replacing what was there in one step."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def _listen(path: Path) -> socket.socket:
    """A Unix stream socket bound at `path`; a socket left by an earlier start is replaced,
    anything else at the path is refused."""
    with contextlib.suppress(FileNotFoundError):
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise ValueError(f"companion socket path {path} is taken")
        path.unlink()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(path))
        os.chmod(path, 0o600)
    except BaseException:
        listener.close()
        raise
    return listener


def _json(body: dict[str, str], status: int) -> Response:
    return JSONResponse(
        body,
        status_code=status,
        headers={"cache-control": "no-store", "x-content-type-options": "nosniff"},
    )


UNAUTHENTICATED = {"status": "denied", "code": "unauthenticated"}
DENIED = {"status": "denied", "code": "denied"}
INVALID = {"status": "invalid"}


class CompanionListener:
    """One bound companion: its token for this start, and the ASGI app on its socket.

    `actor()` gives the companion's actor for a new start (the host's identities remember it);
    `dispatch` answers an operation request as the host's public route does; `refuse` audits
    a refusal by reason class (`no_token`, `bad_token`, `forwarded_header`, `not_listed`),
    rate-limited as the public route's are. Before `open` and after `close`, every request is
    refused as unauthenticated."""

    def __init__(
        self,
        companion: Companion,
        actor: Callable[[], Actor],
        dispatch: Dispatch,
        refuse: Refuse,
    ) -> None:
        self.companion = companion
        self._new_actor, self._dispatch, self._refuse = actor, dispatch, refuse
        self._hash: bytes | None = None
        self._actor: Actor | None = None

    def open(self) -> socket.socket:
        """A new start: a fresh token written beside the socket, and the socket bound."""
        _private_directory(self.companion.socket.parent)
        token = secrets.token_urlsafe(32)  # 256 bits
        _write_private(self.companion.token_file, token)
        self._hash, self._actor = _digest(token), self._new_actor()
        return _listen(self.companion.socket)

    def close(self) -> None:
        self._hash = self._actor = None
        for path in (self.companion.token_file, self.companion.socket):
            with contextlib.suppress(OSError):
                path.unlink()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await receive()
                await send({"type": "websocket.close", "code": 1008})
            return
        reply = await self._reply(scope, receive)
        await reply(scope, receive, send)

    def _known(self, headers: Sequence[tuple[bytes, bytes]]) -> bool | None:
        """True for this start's token, False for another, None for none."""
        given = [v for k, v in headers if k.lower() == b"authorization"]
        if not given:
            return None
        scheme, _, token = given[0].decode("latin-1").partition(" ")
        return (
            len(given) == 1
            and scheme.lower() == "bearer"
            and self._hash is not None
            and hmac.compare_digest(_digest(token.strip()), self._hash)
        )

    async def _reply(self, scope: Scope, receive: Receive) -> Response:
        admitted = await self._admit(scope)
        if isinstance(admitted, Response):
            return admitted
        actor, operation = admitted
        request = Request({**scope, "path_params": {"operation": operation}}, receive)
        request.state.actor = actor
        try:
            return await self._dispatch(request, actor)
        except (ValueError, RecursionError):
            return _json(INVALID, 400)

    async def _admit(self, scope: Scope) -> Response | tuple[Actor, str]:
        """This start's companion and a listed operation, or the refusal: the token first,
        then a forwarded header, the route, and the companion's list."""
        headers = cast(list[tuple[bytes, bytes]], scope["headers"])
        known, actor = self._known(headers), self._actor
        if known is not True or actor is None:
            await self._refuse("no_token" if known is None else "bad_token", None)
            return _json(UNAUTHENTICATED, 401)
        if any(name.lower().startswith(b"x-forwarded-") for name, _ in headers):
            await self._refuse("forwarded_header", actor)
            return _json(INVALID, 400)
        found = ROUTE.fullmatch(scope["path"])
        if found is None or scope["method"] != "POST":
            return _json({"status": "not_found"}, 404)
        operation = unquote(found.group(1))
        if operation not in self.companion.operations:
            await self._refuse("not_listed", actor)
            return _json(DENIED, 403)
        return actor, operation


class CompanionServer(uvicorn.Server):
    """Serves one companion socket beside the host's own server, which handles the signals."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


async def serve_alongside(
    main: uvicorn.Server,
    listeners: Sequence[CompanionListener],
    sockets: list[socket.socket] | None = None,
) -> None:
    """Serve `main`, and each companion once `main` is ready; stop them when `main` stops.

    A companion is never answered before the host has started, and its token and socket are
    removed when the host stops."""
    serving = main.serve() if sockets is None else main.serve(sockets)
    if not listeners:
        await serving
        return
    running = asyncio.create_task(serving)
    while not main.started and not running.done():
        await asyncio.sleep(0.02)
    servers: list[tuple[CompanionServer, asyncio.Task[None]]] = []
    try:
        if main.started:
            for listener in listeners:
                bound = listener.open()
                server = CompanionServer(
                    uvicorn.Config(
                        listener,
                        lifespan="off",
                        access_log=False,
                        proxy_headers=False,
                        log_level="warning",
                    )
                )
                servers.append((server, asyncio.create_task(server.serve([bound]))))
        await running
    finally:
        for server, _ in servers:
            server.should_exit = True
        await asyncio.gather(*(task for _, task in servers), return_exceptions=True)
        for listener in listeners:
            listener.close()
        if not running.done():
            main.should_exit = True
            await asyncio.gather(running, return_exceptions=True)


__all__ = [
    "Companion",
    "CompanionListener",
    "CompanionServer",
    "bind_companions",
    "check_operations",
    "companions_of",
    "declared_companions",
    "serve_alongside",
]
