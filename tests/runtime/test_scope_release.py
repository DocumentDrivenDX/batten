"""A request scope's slot is given back when its cleanup has ended, not before."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
from batten.contracts import (
    Actor,
    ArtifactRef,
    ExecutionScope,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.runtime import Host

ARTIFACT = ArtifactRef("app-1", "digest-1")
ALEX = Actor("alex", "session-1")
PINS = {"read.consistency": "request-snapshot-1"}


async def _wait_through_cancellation(release: asyncio.Event) -> None:
    while not release.is_set():
        try:
            await release.wait()
        except asyncio.CancelledError:
            pass


class Services:
    """Allows everything; calls and request cleanup last until `release` is set."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.cleaned = False

    async def check(self, actor: Actor, operation: str) -> bool:
        return True

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        return None

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.started.set()
        await _wait_through_cancellation(self.release)
        return OperationOutcome("succeeded", "", {})

    def capabilities(self) -> dict[str, str]:
        return dict(PINS)

    @asynccontextmanager
    async def open_request(self, scope: ExecutionScope) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            await _wait_through_cancellation(self.release)
            self.cleaned = True

    async def invoke_selected(
        self, call: OperationCall, selection: object
    ) -> OperationOutcome:
        return await self.invoke(call)

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def services() -> AsyncGenerator[Services]:
    services = Services()
    try:
        yield services
    finally:
        services.release.set()  # a failed test must not leave the loop waiting


async def _host(services: Services) -> Host:
    host = Host(
        HostConfig(ARTIFACT, (Operation("read", False),), 1, 0.05, PINS),
        HostServices(services, services, services),
    )
    await host.start()
    assert await host.admit(ARTIFACT)
    return host


async def _scope(host: Host) -> ExecutionScope:
    return await host.open_scope(
        ALEX, "request", api_digest="api", consistency="request-snapshot-1"
    )


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def _assert_one_slot_again(host: Host, closed: ExecutionScope) -> None:
    taken = await _scope(host)
    # Asking again about the old scope answers `closed` and frees nothing.
    assert (await host.close_scope(closed)).state == "closed"
    with pytest.raises(RuntimeError, match="scope limit"):
        await _scope(host)
    assert (await host.close_scope(taken)).state == "closed"
    assert (await host.aclose()).state == "closed"


async def test_a_slot_returns_when_a_cleanup_slower_than_both_attempts_ends(
    services: Services,
) -> None:
    host = await _host(services)
    scope = await _scope(host)
    with pytest.raises(RuntimeError, match="cleanup pending"):
        async with host.open_selected_session(scope, consistency="request-snapshot-1"):
            pass
    assert (await host.close_scope(scope)).state == "draining"
    assert not services.cleaned
    with pytest.raises(RuntimeError, match="scope limit"):
        await _scope(host)

    services.release.set()
    await _settle()

    assert services.cleaned
    await _assert_one_slot_again(host, scope)


async def test_a_slot_returns_when_a_call_outlasting_its_scope_ends(
    services: Services,
) -> None:
    host = await _host(services)
    scope = await host.open_scope(ALEX, "request")
    call = asyncio.create_task(
        host.invoke(OperationCall("read", {}, ALEX, scope=scope))
    )
    await asyncio.wait_for(services.started.wait(), 1)
    assert (await host.close_scope(scope)).state == "draining"
    with pytest.raises(RuntimeError, match="scope limit"):
        await _scope(host)

    services.release.set()
    await asyncio.wait({call})
    await _settle()

    await _assert_one_slot_again(host, scope)


async def test_a_slot_returns_when_the_caller_stops_waiting_for_the_close(
    services: Services,
) -> None:
    host = await _host(services)
    scope = await _scope(host)
    with pytest.raises(RuntimeError, match="cleanup pending"):
        async with host.open_selected_session(scope, consistency="request-snapshot-1"):
            pass
    closing = asyncio.create_task(host.close_scope(scope))
    await asyncio.sleep(0)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    with pytest.raises(RuntimeError, match="scope limit"):
        await _scope(host)

    services.release.set()
    await _settle()

    await _assert_one_slot_again(host, scope)


async def test_a_cleanup_that_never_ends_keeps_its_slot_and_holds_shutdown(
    services: Services,
) -> None:
    host = await _host(services)
    scope = await _scope(host)
    with pytest.raises(RuntimeError, match="cleanup pending"):
        async with host.open_selected_session(scope, consistency="request-snapshot-1"):
            pass
    assert (await host.close_scope(scope)).state == "draining"
    await asyncio.sleep(0.1)
    with pytest.raises(RuntimeError, match="scope limit"):
        await _scope(host)
    assert (await host.aclose()).state == "draining"

    services.release.set()
    await _settle()
    assert (await host.aclose()).state == "closed"
