"""Shared setup for the TypeScript hook tests: fixtures, a host with capabilities, fakes.

The host mirrors `tests/runtime/test_hooks.py`, with storage, egress and jobs bound so a
hook module can reach each of them through its context."""

from __future__ import annotations

import hashlib
import shutil
from contextlib import asynccontextmanager
from dataclasses import fields
from pathlib import Path

import pytest
from batten.capabilities import (
    EgressBinding,
    HostCapabilities,
    JobsBindingConfig,
    StorageBindingConfig,
    with_hooks,
)
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationOutcome,
)
from batten.jobs import StoreBackend
from batten.jobs.memory import MemoryStore
from batten.network.egress import Caps, RawResponse
from batten.nodehook import NodeRun, node_hook
from batten.nodehook._node import locate
from batten.runtime import create_host
from batten.storage import Limits
from batten.storage.local import create_store, initialize

FIXTURES = Path(__file__).with_name("node_hooks")
ARTIFACT = ArtifactRef("app", "digest")
ALEX = Actor("alex")
KEY = "0123456789abcdef0123456789abcdef"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")


def _gates_network() -> bool:
    try:
        return locate(None).gates_network
    except ValueError:
        return False


# Node before 25 does not deny the network; the tests there opt in, as local development does.
UNGATED = not _gates_network()
SETTINGS = {
    "connections": [{"id": "crm", "host": "api.example.com", "methods": ["GET"]}],
    "storage": [
        {
            "interface": "batten.storage.objects/1",
            "resource": "attachments",
            "operations": ["read", "stat", "write", "list", "delete"],
            "features": ["create_only"],
            "concurrency_domain": "adapter_managed",
        }
    ],
    "jobs": [{"id": "import", "function": "run-import"}],
}


def digest(name: str) -> str:
    return hashlib.sha256((FIXTURES / f"{name}.mjs").read_bytes()).hexdigest()


def hook(
    name: str,
    runs: list[NodeRun] | None = None,
    *,
    max_message_bytes: int = 1_048_576,
    max_messages: int = 1_000,
    max_stderr_bytes: int = 16_384,
):
    """The fixture module admitted by its own digest; each call's `NodeRun` goes to `runs`."""
    return node_hook(
        FIXTURES / f"{name}.mjs",
        digest(name),
        max_message_bytes=max_message_bytes,
        max_messages=max_messages,
        max_stderr_bytes=max_stderr_bytes,
        observe=None if runs is None else runs.append,
        allow_ungated_network=UNGATED,
    )


class Allow:
    async def check(self, actor, operation):
        return True


class Capture:
    def __init__(self):
        self.frames = []

    @asynccontextmanager
    async def scope(self, actor, operation, invocation):
        yield

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((operation, status))


class Echo:
    """The wrapped execution: counts calls and returns the operation it ran."""

    def __init__(self):
        self.calls = 0
        self.inputs = []

    async def prepare(self):
        return None

    async def invoke(self, call):
        self.calls += 1
        self.inputs.append(dict(call.inputs))
        return OperationOutcome(
            "succeeded", f"inner-{self.calls}", {"inner": call.operation}
        )

    async def aclose(self):
        return None


class Gate:
    def __init__(self):
        self.host = None

    def scope_active(self, scope):
        return self.host is not None and self.host.scope_active(scope)


class Transport:
    """A fake egress transport: records each request and answers with JSON."""

    def __init__(self):
        self.sent = []

    async def send(self, *, host, method, target, headers, body, timeout_ms, max_bytes):
        self.sent.append((host, method, target))
        return RawResponse(200, {"Content-Type": "application/json"}, b'{"found": 1}')


def limits() -> Limits:
    values = {field.name: 4096 for field in fields(Limits)}
    values.update(max_object_bytes=65536, max_chunk_bytes=32, max_active_transfers=4)
    return Limits(**values)


class Built:
    def __init__(self, host, capture, echo, transport, provider):
        self.host, self.capture, self.echo = host, capture, echo
        self.transport, self.provider = transport, provider

    async def aclose(self):
        await self.host.aclose()
        await self.provider.aclose()


async def build(tmp_path: Path, hooks, timeout: float = 10.0) -> Built:
    capture, echo, gate, transport = Capture(), Echo(), Gate(), Transport()
    await initialize(tmp_path / "objects")
    provider = create_store(tmp_path / "objects", limits())
    await provider.prepare()
    caps = HostCapabilities(
        gate,
        capture,
        SETTINGS,
        egress=EgressBinding(
            transport, Caps(approved_hosts=frozenset({"api.example.com"}))
        ),
        storage=StorageBindingConfig({"attachments": provider}),
        jobs=JobsBindingConfig(StoreBackend(MemoryStore())),
    )
    operations = (Operation("a", True), Operation("b", False))
    host = create_host(
        HostConfig(ARTIFACT, operations, 2, timeout),
        HostServices(Allow(), capture, with_hooks(echo, hooks, caps), "owned"),
    )
    gate.host = host
    await host.start()
    await host.admit(ARTIFACT)
    return Built(host, capture, echo, transport, provider)
