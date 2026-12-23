"""A bundled app's host serves calls that overlap, as the plain local host does."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from _ungated import cli_args
from batten.contracts import (
    Actor,
    ArtifactRef,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local import _app_cli
from batten.hosting.local._app_cli import (
    BUNDLED_CONCURRENCY,
    _prepared,
    _run,
    bundled_host,
)
from batten.hosting.local._bundle_capabilities import BundleCapabilities
from batten.umf_postgres.local.prepared import PreparedCommand

# The worker decides who may call it; an action that declares nothing is refused.
POLICY = {"kind": "policy", "profile": "p", "resources": []}

ARTIFACT = ArtifactRef("app-1", "digest-1")
ALEX = Actor("alex", "session-1")
OPERATIONS = (Operation("snapshot", False), Operation("note", True))


class Identity:
    async def check(self, actor: Actor, operation: str) -> bool:
        return True


class Observations:
    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None, None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        return None


class Worker:
    """Holds each call until every expected call has arrived."""

    def __init__(self, expected: int) -> None:
        self.expected = expected
        self.arrived = 0
        self.all_here = asyncio.Event()

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.arrived += 1
        if self.arrived == self.expected:
            self.all_here.set()
        await asyncio.wait_for(self.all_here.wait(), 1.0)
        return OperationOutcome("succeeded", call.key or "", {})

    async def aclose(self) -> None:
        return None


async def test_overlapping_calls_reach_the_worker_together() -> None:
    worker = Worker(BUNDLED_CONCURRENCY)
    host = bundled_host(ARTIFACT, OPERATIONS, Identity(), Observations(), worker)
    async with host:
        assert await host.admit(ARTIFACT)
        reads = [OperationCall("snapshot", {}, ALEX) for _ in range(2)]
        writes = [
            OperationCall("note", {}, ALEX, f"{n:032x}")
            for n in range(BUNDLED_CONCURRENCY - 2)
        ]
        outcomes = await asyncio.gather(*(host.invoke(c) for c in reads + writes))
    assert BUNDLED_CONCURRENCY > 1
    assert [o.status for o in outcomes] == ["succeeded"] * BUNDLED_CONCURRENCY


def bundle_files(profile: str) -> dict[str, bytes]:
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [
            {
                "extensions": {
                    "umf.actions": {
                        "actions": [{"id": "note", "authorization": POLICY}]
                    }
                }
            }
        ],
    }).encode()
    prepared = json.dumps({
        "format": profile,
        "sourceSha256": hashlib.sha256(source).hexdigest(),
        "operations": ["note"],
    }).encode()
    members = {"prepared.json": prepared, "worker.mjs": b"w"}
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {
            "id": "example.app",
            "sha256": hashlib.sha256(source).hexdigest(),
            "path": "application.umf.json",
        },
        "prepared": {n: hashlib.sha256(d).hexdigest() for n, d in members.items()},
    }).encode()
    return {"manifest.json": manifest, "application.umf.json": source, **members}


@pytest.mark.parametrize(
    "profile", ["umf.app.local-postgres/1", "umf.app.local-postgres/2"]
)
def test_both_prepared_profiles_are_admitted(profile: str) -> None:
    found = _prepared(bundle_files(profile))
    assert found[0].id == "example.app" and found[1].value["format"] == profile


def test_an_unknown_prepared_profile_is_refused() -> None:
    with pytest.raises(ValueError, match="profile or source differs"):
        _prepared(bundle_files("umf.app.local-postgres/3"))


class Recording(Worker):
    def __init__(self) -> None:
        super().__init__(1)
        self.seen: list[OperationCall] = []

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.seen.append(call)
        return OperationOutcome("succeeded", call.key or "", {})


async def test_operation_passes_issued_at_and_cursor_to_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    worker = Recording()
    monkeypatch.setattr(_app_cli, "AppWorkerPostgres", lambda *_, **__: worker)
    command = PreparedCommand(
        "d" * 64,
        {"operations": ["note"], "actors": [{"id": "alex", "name": "A", "roles": []}]},
    )
    args = cli_args(
        port=8999,
        init=False,
        readmit=False,
        operation="note",
        actor="alex",
        inputs="{}",
        key="0123456789abcdef0123456789abcdef",
        phase="invoke",
        issued_at="2026-01-17T12:00:00Z",
        cursor="c1",
        profile=None,
    )
    status = await _run(
        args,
        ARTIFACT,
        command,
        tmp_path,
        tmp_path,
        BundleCapabilities({}, {}),
        {},
        {"note": None},
    )
    assert status == 0
    assert worker.seen[0].issued_at == "2026-01-17T12:00:00Z"
    assert worker.seen[0].cursor == "c1"
    assert json.loads(capsys.readouterr().out)["status"] == "succeeded"


@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize("committing", [False, True])
def test_a_serialization_failure_is_a_certain_rollback_even_at_commit(
    multi: bool, committing: bool
) -> None:
    import psycopg
    from batten.umf_postgres.local._outcome import refused

    for error in (
        psycopg.errors.SerializationFailure(),
        psycopg.errors.DeadlockDetected(),
    ):
        outcome = refused(error, "k", multi=multi, read=False, committing=committing)
        assert outcome.status == "unavailable"
