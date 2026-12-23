"""A real Host, a local object store and one ASGI client for the transfer tests."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, fields
from pathlib import Path

from batten.asgi import LocalIdentities, Transfers, create_app, transfer_route
from batten.capabilities import (
    Context,
    HostCapabilities,
    Proceed,
    StorageBindingConfig,
    with_hooks,
)
from batten.contracts import (
    Actor,
    ArtifactRef,
    ExecutionScope,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
    audit_facts,
)
from batten.runtime import Host, create_host
from batten.storage import Limits
from batten.storage.local import LocalProvider, create_store, initialize
from starlette.requests import Request
from starlette.types import ASGIApp, Message

ORIGIN = "http://127.0.0.1:8820"
ARTIFACT = ArtifactRef("app", "digest")
STORAGE = [
    {
        "resource": "attachments",
        "interface": "batten.storage.objects/1",
        "operations": ["read", "write"],
        "features": ["create_only"],
        "concurrency_domain": "adapter_managed",
    }
]
PEOPLE = {
    "alex": {
        "profile": {"name": "Alex"},
        "operations": ["attach", "attach_new", "fetch"],
    },
    "blake": {
        "profile": {"name": "Blake"},
        "operations": ["attach", "attach_new", "fetch"],
    },
}
BODY = b"<script>fabricated</script>"


class People(LocalIdentities):
    """Local identities whose operations can be taken away while a token is pending."""

    lost: frozenset[str] = frozenset()

    async def check(self, actor: Actor, operation: str) -> bool:
        return operation not in self.lost and await super().check(actor, operation)


class Log:
    def __init__(self) -> None:
        self.frames: list[tuple[str, str, str, str]] = []
        self.codes: list[str | None] = []
        self.failing = ""

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None, None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if self.failing and operation.startswith(self.failing):
            raise RuntimeError("fabricated audit outage")
        facts = audit_facts()
        self.codes.append(facts.code if facts else None)
        self.frames.append((actor.subject, operation, invocation, status))


class Nothing:
    async def prepare(self) -> None: ...
    async def invoke(self, call: OperationCall) -> OperationOutcome:
        return OperationOutcome("succeeded", "x", {})

    async def aclose(self) -> None: ...


class Gate:
    host: Host | None = None

    def scope_active(self, scope: ExecutionScope) -> bool:
        return self.host is not None and self.host.scope_active(scope)


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict[str, object]:
        return json.loads(self.body)


async def send(
    app: ASGIApp,
    method: str,
    path: str,
    *parts: bytes,
    headers: dict[str, str] | None = None,
    stall: bool = False,
    disconnect: bool = False,
) -> Reply:
    """One ASGI request whose body arrives in `parts`, then ends, stalls or drops."""
    sent = {"host": ORIGIN.removeprefix("http://"), "origin": ORIGIN, **(headers or {})}
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "scheme": "http",
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8820),
        "headers": [(k.encode(), v.encode()) for k, v in sent.items()],
    }
    more = stall or disconnect
    incoming: list[Message] = [
        {"type": "http.request", "body": part, "more_body": True} for part in parts
    ]
    if not more:
        incoming.append({"type": "http.request", "body": b"", "more_body": False})
    outgoing: list[Message] = []

    async def receive() -> Message:
        if incoming:
            return incoming.pop(0)
        if disconnect:
            return {"type": "http.disconnect"}
        await asyncio.Event().wait()
        raise AssertionError

    async def collect(message: Message) -> None:
        outgoing.append(message)

    await app(scope, receive, collect)
    if not outgoing:
        return Reply(0, {}, b"")  # the client left before any answer
    start = outgoing[0]
    return Reply(
        start["status"],
        {k.decode(): v.decode() for k, v in start["headers"]},
        b"".join(m.get("body", b"") for m in outgoing[1:]),
    )


@dataclass
class Lab:
    app: ASGIApp
    host: Host
    log: Log
    people: People
    transfers: Transfers
    root: Path

    def login(self, person: str) -> str:
        cookie = self.people.login(person)
        assert cookie is not None
        return cookie

    async def token(self, cookie: str, operation: str, **inputs: object) -> str:
        return str((await self.issued(cookie, operation, **inputs))["token"])

    async def issued(
        self, cookie: str, operation: str, **inputs: object
    ) -> dict[str, object]:
        reply = await send(
            self.app,
            "POST",
            f"/api/operations/{operation}",
            json.dumps({"inputs": inputs}).encode(),
            headers={
                "cookie": f"batten_local={cookie}",
                "content-type": "application/json",
            },
        )
        assert reply.status == 200, reply.body
        result = reply.json()["result"]
        assert isinstance(result, dict)
        return result

    async def put(
        self, cookie: str, token: str, *parts: bytes, media: str = "text/html", **how
    ) -> Reply:
        headers = {
            "cookie": f"batten_local={cookie}",
            "x-batten-transfer": token,
            "content-type": media,
        }
        return await send(
            self.app, "PUT", "/api/transfers", *parts, headers=headers, **how
        )

    async def get(self, cookie: str, token: str, **extra: str) -> Reply:
        headers = {"cookie": f"batten_local={cookie}", "x-batten-transfer": token}
        return await send(
            self.app, "POST", "/api/transfers", headers={**headers, **extra}
        )

    async def stored(self, cookie: str, body: bytes = BODY) -> None:
        token = await self.token(cookie, "attach", size=len(body))
        assert (await self.put(cookie, token, body)).status == 200

    def blobs(self) -> int:
        return sum(1 for p in (self.root / "blobs").iterdir() if p.is_file())


def limits() -> Limits:
    values = {field.name: 1 << 20 for field in fields(Limits)}
    values.update(max_chunk_bytes=1 << 16, max_active_transfers=4, max_depth=8)
    return Limits(**values)


@asynccontextmanager
async def running(
    tmp_path: Path, transfers: Transfers, timeout: float = 5.0
) -> AsyncGenerator[Lab]:
    root = tmp_path / "objects"
    await initialize(root)
    provider: LocalProvider = create_store(root, limits())
    await provider.prepare()
    log, gate = Log(), Gate()
    people = People(PEOPLE, max_sessions=8, ttl_seconds=60.0)

    async def attach(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        token = await transfers.upload(
            call,
            resource="attachments",
            key=str(call.inputs.get("key", "doc")),
            size_bytes=int(str(call.inputs["size"])),
            media_type="text/html",
        )
        return OperationOutcome("succeeded", "x", {"token": token})

    async def attach_new(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        token, object_id = await transfers.upload_assigned(
            call,
            resource="attachments",
            size_bytes=int(str(call.inputs["size"])),
            media_type="text/html",
        )
        return OperationOutcome("succeeded", "x", {"token": token, "id": object_id})

    async def fetch(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        token = await transfers.download(
            call,
            resource="attachments",
            key="doc",
            media_type="text/html",
            filename='q"1é.html',
        )
        return OperationOutcome("succeeded", "x", {"token": token})

    caps = HostCapabilities(
        gate,
        log,
        {"storage": STORAGE},
        storage=StorageBindingConfig({"attachments": provider}),
    )
    execution = with_hooks(
        Nothing(), {"attach": attach, "attach_new": attach_new, "fetch": fetch}, caps
    )
    host = create_host(
        HostConfig(
            ARTIFACT,
            (
                Operation("attach", True),
                Operation("attach_new", True),
                Operation("fetch", False),
            ),
            4,
            timeout,
        ),
        HostServices(people, log, execution, "owned"),
    )
    gate.host = host

    def person(request: Request) -> Actor | None:
        return people.resolve(request.cookies.get("batten_local"))

    app = create_app(
        host,
        people,
        tmp_path,
        origin=ORIGIN,
        max_body_bytes=256,
        scoped=True,
        additional_routes=(
            transfer_route(transfers, host, person, caps.stores.transfer),
        ),
    )
    async with host:
        assert await host.admit(ARTIFACT)
        yield Lab(app, host, log, people, transfers, root)
    await provider.aclose()
