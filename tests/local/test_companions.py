"""An application's own server calling its host as a companion (SD-023).

The release declares the companion and what it may call; the operator binds it to a socket.
Only a request with this start's token, and no forwarded identity, reaches the operation
route on it, and the call still passes the operation's declared roles."""

from __future__ import annotations

import asyncio
import json
import shutil
import stat
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import mkdtemp
from typing import Any
from unittest.mock import patch
from zipfile import ZipFile

import httpx2 as httpx
import pytest
import uvicorn
from _stream import free_port
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.hosting.databricks import _deployment, _preparation
from batten.hosting.databricks._deployment import pin
from batten.hosting.local._companions import (
    Companion,
    CompanionListener,
    bind_companions,
    check_operations,
    declared_companions,
    serve_alongside,
)
from prepare_databricks_app import prepare
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

KEY = "0123456789abcdef0123456789abcdef"
HOST = "app.example.cloud.databricks.com"
USER = "user:person@example.org"
ACTIONS: tuple[dict[str, object], ...] = (
    {"id": "bare"},
    {
        "id": "roled",
        "authorization": {"kind": "roles", "profile": "p", "roles": ["member"]},
    },
    {
        "id": "chores",
        "authorization": {"kind": "roles", "profile": "p", "roles": ["worker"]},
    },
)
DECLARED = {"companions": [{"id": "helper", "operations": ["chores", "roled"]}]}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


@contextmanager
def short_directory() -> Generator[Path]:
    """A short directory for sockets: a Unix socket path is at most about 100 bytes."""
    root = Path(mkdtemp(prefix="bc-", dir="/tmp"))
    try:
        yield root / "companion"
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def sockets() -> Generator[Path]:
    with short_directory() as root:
        yield root


class Worker:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Actor]] = []

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append((call.operation, call.actor))
        return OperationOutcome("succeeded", call.key or "", {})

    async def aclose(self) -> None:
        return None


def _bundle(tmp_path: Path, declared: object) -> Path:
    """A prepared release whose `capabilities.json` declares `declared`."""
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [{"extensions": {"umf.actions": {"actions": list(ACTIONS)}}}],
        "extensions": {"umf.app": {"roles": [{"id": "member"}, {"id": "worker"}]}},
    }).encode()
    prepared = json.dumps({
        "format": "umf.app.local-postgres/1",
        "sourceSha256": pin("example.app", source)["sha256"],
        "operations": [action["id"] for action in ACTIONS],
    }).encode()
    worker, settings = b"original worker", json.dumps(declared).encode()
    members = {"prepared.json": prepared, "worker.mjs": worker}
    members["capabilities.json"] = settings
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {**pin("example.app", source), "path": "application.umf.json"},
        "prepared": {name: pin("x", raw)["sha256"] for name, raw in members.items()},
    })
    archive = tmp_path / "app.bab"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", manifest)
        bundle.writestr("application.umf.json", source)
        for name, raw in members.items():
            bundle.writestr(name, raw)
    return archive


def _deployment_for(
    tmp_path: Path, declared: object, people: dict[str, object]
) -> tuple[Path, Path, str]:
    archive = _bundle(tmp_path, declared)
    for name in ("worker.mjs", "app.js", "app.css"):
        (tmp_path / name).write_bytes(f"hosted {name}".encode())
    identities = tmp_path / "identities.json"
    identities.write_text(json.dumps(people))
    with patch.object(
        _preparation, "compile_install_statements", return_value=["SELECT 1"]
    ):
        approval = prepare(
            archive,
            tmp_path,
            identities,
            "postgres:example/app",
            authors=("user:author@example.invalid",),
        )
    return archive, tmp_path, approval


def _people(socket: Path | None, roles: list[str] | None = None) -> dict[str, object]:
    """The operator's identity map: one person, and the companion bound to `socket` with
    `roles` (the worker's, unless given)."""
    held = ["worker"] if roles is None else roles
    people: dict[str, Any] = {
        "identityBindings": [
            {"principal": USER, "subject": "123@456", "key": "business-key"}
        ],
        "roles": [{"role": "member", "principals": [USER]}],
    }
    if socket is not None:
        people["companions"] = [{"id": "helper", "socket": str(socket)}]
        people["roles"].extend(
            {"role": role, "principals": ["companion:helper"]} for role in held
        )
    return people


@pytest.mark.parametrize(
    "value",
    [
        {},
        [{"id": "helper"}],
        [{"id": "Helper", "operations": ["a"]}],
        [{"id": "helper", "operations": []}],
        [{"id": "helper", "operations": ["a", "a"]}],
        [{"id": "helper", "operations": ["a"]}, {"id": "helper", "operations": ["b"]}],
    ],
)
def test_a_malformed_declaration_is_refused(value: object) -> None:
    with pytest.raises(ValueError, match="invalid companions"):
        declared_companions({"companions": value})


def test_the_declaration_names_only_the_releases_operations() -> None:
    declared = declared_companions({"companions": DECLARED["companions"]})
    check_operations(declared, ("bare", "roled", "chores"))
    with pytest.raises(ValueError, match="does not declare: nope"):
        check_operations({"helper": frozenset({"nope", "snapshot"})}, ("bare",))


def test_a_binding_the_release_does_not_declare_refuses_start() -> None:
    declared = {"helper": frozenset({"chores"})}
    with pytest.raises(ValueError, match="declares no companion other"):
        bind_companions(declared, [{"id": "other", "socket": "/tmp/x/s.sock"}])
    with pytest.raises(ValueError, match="absolute socket path"):
        bind_companions(declared, [{"id": "helper", "socket": "relative.sock"}])
    with pytest.raises(ValueError, match="absolute socket path"):
        bind_companions(declared, [{"id": "helper", "socket": "/" + "x" * 120}])
    assert bind_companions(declared, []) == ()


class Recorded:
    """A stand-in for a host's operation route, and its refusal audit."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Actor]] = []
        self.refused: list[tuple[str, str]] = []
        self.starts = 0

    def actor(self) -> Actor:
        self.starts += 1
        return Actor("companion:helper", session=f"start-{self.starts}", kind="service")

    async def dispatch(self, request: Request, actor: Actor) -> Response:
        body = await request.json()
        self.calls.append((request.path_params["operation"], actor))
        return JSONResponse({"status": "succeeded", "echo": body}, status_code=200)

    async def refuse(self, reason: str, actor: Actor | None) -> None:
        self.refused.append((reason, "" if actor is None else actor.subject))


@asynccontextmanager
async def serving(
    listener: CompanionListener,
) -> AsyncGenerator[httpx.AsyncClient]:
    """The host's own server on a loopback port, and the companion's socket beside it."""
    main = uvicorn.Server(
        uvicorn.Config(
            Starlette(), host="127.0.0.1", port=free_port(), log_level="warning"
        )
    )
    task = asyncio.create_task(serve_alongside(main, [listener]))
    socket = listener.companion.socket
    for _ in range(250):
        if socket.exists() or task.done():
            break
        await asyncio.sleep(0.02)
    transport = httpx.AsyncHTTPTransport(uds=str(socket))
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://companion"
        ) as client:
            yield client
    finally:
        main.should_exit = True
        await task


async def test_the_socket_admits_only_this_starts_token(sockets: Path) -> None:
    recorded = Recorded()
    companion = Companion(
        "helper", frozenset({"chores", "roled"}), sockets / "helper.sock"
    )
    listener = CompanionListener(
        companion, recorded.actor, recorded.dispatch, recorded.refuse
    )
    call = {"inputs": {}, "key": KEY}
    async with serving(listener) as client:
        token = companion.token_file.read_text()
        assert stat.S_IMODE(companion.token_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(sockets.stat().st_mode) == 0o700
        bearer = {"authorization": f"Bearer {token}"}
        missing = await client.post("/api/operations/chores", json=call)
        wrong = await client.post(
            "/api/operations/chores",
            json=call,
            headers={"authorization": "Bearer " + "x" * 43},
        )
        forwarded = await client.post(
            "/api/operations/chores",
            json=call,
            headers={**bearer, "x-forwarded-email": "person@example.org"},
        )
        unlisted = await client.post("/api/operations/bare", json=call, headers=bearer)
        listed = await client.post("/api/operations/chores", json=call, headers=bearer)
        elsewhere = await client.post("/api/session", json=call, headers=bearer)
        read = await client.get("/api/operations/chores", headers=bearer)
    assert (missing.status_code, missing.json()) == (
        401,
        {"status": "denied", "code": "unauthenticated"},
    )
    assert wrong.status_code == 401
    assert (forwarded.status_code, forwarded.json()) == (400, {"status": "invalid"})
    assert (unlisted.status_code, unlisted.json()) == (
        403,
        {"status": "denied", "code": "denied"},
    )
    assert (listed.status_code, listed.json()["echo"]) == (200, call)
    assert (elsewhere.status_code, read.status_code) == (404, 404)
    assert recorded.calls == [
        ("chores", Actor("companion:helper", session="start-1", kind="service"))
    ]
    assert recorded.refused == [
        ("no_token", ""),
        ("bad_token", ""),
        ("forwarded_header", "companion:helper"),
        ("not_listed", "companion:helper"),
    ]
    assert token not in repr(recorded.refused)
    assert not companion.token_file.exists() and not companion.socket.exists()


async def test_a_restart_rotates_the_token(sockets: Path) -> None:
    recorded = Recorded()
    companion = Companion("helper", frozenset({"chores"}), sockets / "helper.sock")
    listener = CompanionListener(
        companion, recorded.actor, recorded.dispatch, recorded.refuse
    )
    call = {"inputs": {}, "key": KEY}
    async with serving(listener) as client:
        first = companion.token_file.read_text()
        assert (
            await client.post(
                "/api/operations/chores",
                json=call,
                headers={"authorization": f"Bearer {first}"},
            )
        ).status_code == 200
    async with serving(listener) as client:
        second = companion.token_file.read_text()
        old = await client.post(
            "/api/operations/chores",
            json=call,
            headers={"authorization": f"Bearer {first}"},
        )
        new = await client.post(
            "/api/operations/chores",
            json=call,
            headers={"authorization": f"Bearer {second}"},
        )
    assert first != second
    assert (old.status_code, new.status_code) == (401, 200)
    assert [actor.session for _, actor in recorded.calls] == ["start-1", "start-2"]


def _listener_at(path: Path) -> CompanionListener:
    recorded = Recorded()
    return CompanionListener(
        Companion("helper", frozenset({"chores"}), path),
        recorded.actor,
        recorded.dispatch,
        recorded.refuse,
    )


def test_a_loose_directory_that_exists_is_made_private(sockets: Path) -> None:
    sockets.mkdir()
    sockets.chmod(0o755)
    listener = _listener_at(sockets / "helper.sock")
    listener.open().close()
    assert stat.S_IMODE(sockets.stat().st_mode) == 0o700
    assert stat.S_IMODE((sockets / "helper.sock").stat().st_mode) == 0o600
    listener.close()


def test_a_directory_another_user_owns_is_refused(sockets: Path) -> None:
    """The guide's example is under `/tmp`, where another user may have made it first."""
    sockets.mkdir(mode=0o700)
    with (
        patch("os.getuid", return_value=sockets.stat().st_uid + 1),
        pytest.raises(ValueError, match="is not the host's own"),
    ):
        _listener_at(sockets / "helper.sock").open()
    assert list(sockets.iterdir()) == []


def test_a_path_that_is_not_a_socket_is_refused(sockets: Path) -> None:
    sockets.mkdir(mode=0o700)
    (sockets / "helper.sock").write_text("someone else's")
    with pytest.raises(ValueError, match="is taken"):
        _listener_at(sockets / "helper.sock").open()
