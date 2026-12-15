"""CONTRACT-035 cases 1 to 5, 8 and 9 on the approval desk, against real PostgreSQL 18.

The model seeds one row: group `reviewers` may `decide` every request. Every other row is
written here as the desk's batch role, because the desk has no operation for it."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncGenerator, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx2 as httpx
import psycopg
import pytest
from approval_desk.cli import application
from approval_desk.operations import ApprovalOperations
from batten.contracts import Execution, OperationCall, OperationOutcome
from batten.hosting.local import LocalApplication, LocalRuntime, LocalSettings
from batten.tables import TablePort

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
ASSETS = ROOT / "examples/approval-desk/web"
PORT = 8831
ORIGIN = f"http://127.0.0.1:{PORT}"
# Both hold the `decide` operation and belong to no group. One has a group's id as subject.
OUTSIDERS = ("drew", "reviewers")


@dataclass
class Desk:
    local: LocalRuntime
    ran: list[str]
    keys: int = field(default=0)

    async def call(
        self, who: str, operation: str, **inputs: object
    ) -> OperationOutcome:
        actor = self.local.identities.resolve(self.local.identities.login(who))
        assert actor is not None
        key = None
        if operation not in {"list", "get", "locate"}:
            self.keys += 1
            key = f"{self.keys:032x}"
        return await self.local.host.invoke(
            OperationCall(operation, inputs, actor, key)
        )

    async def submitted(self, who: str) -> dict[str, object]:
        """A new request by `who`, as the inputs of an approval."""
        assert (await self.call(who, "submit", title="Lunch")).status == "succeeded"
        listed: Any = (await self.call(who, "list")).result["rows"]
        (row,) = [r for r in listed if r["owner"] == who and r["state"] == "pending"]
        self.ran.clear()
        return {"id": row["id"], "revision": row["revision"], "decision": "approved"}

    async def decide(self, who: str, request: Mapping[str, object]) -> object:
        """The refusal's code, or None. A refused decision never reaches the desk."""
        self.ran.clear()
        found = await self.call(who, "decide", **request)
        assert ("decide" in self.ran) == (found.status == "succeeded"), found
        return found.code

    @contextmanager
    def batch(self) -> Generator[psycopg.Connection[Any]]:
        with psycopg.connect(self.local.tables.server.get_uri()) as db:
            db.execute("SET ROLE approval_batch")
            yield db

    def grant(self, *row: str | None) -> None:
        """subject_kind, subject, resource_id, effect, expires_at"""
        with self.batch() as db:
            db.execute(
                "INSERT INTO approval_app.entitlements (id, subject_kind, subject, action,"
                " resource_kind, resource_id, effect, expires_at) VALUES"
                " (gen_random_uuid()::text, %s, %s, 'decide', 'request', %s, %s, %s)",
                row,
            )


def recorded(ran: list[str]) -> Any:
    class Recording(ApprovalOperations):
        async def invoke(
            self, call: OperationCall, page_size: int | None = None
        ) -> OperationOutcome:
            ran.append(call.operation)
            return await super().invoke(call, page_size)

    def execution(tables: TablePort, subjects: Mapping[str, str]) -> Execution:
        return Recording(tables, subjects)

    return execution


def definition(ran: list[str]) -> LocalApplication:
    desk = application(MODEL, ASSETS)
    reviewer = desk.people["blake"]
    return replace(
        desk,
        people={**desk.people, **dict.fromkeys(OUTSIDERS, reviewer)},
        native_people={
            **desk.native_people,
            **{who: f"approval_outsider_{who}" for who in OUTSIDERS},
        },
        execution=recorded(ran),
    )


def runtime(data: Path, ran: list[str]) -> LocalRuntime:
    settings = LocalSettings(data, PORT, 4, 60.0, 65536, 16, 600.0)
    return LocalRuntime(definition(ran), settings)


@pytest.fixture(scope="module")
def initialized(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One initialized data directory. Each test copies it, for `init` takes seconds."""
    data = tmp_path_factory.mktemp("desk") / "data"

    async def initialize() -> None:
        local = runtime(data, [])
        try:
            await local.initialize()
        finally:
            await local.aclose()

    asyncio.run(initialize())
    return data


@pytest.fixture
async def desk(initialized: Path, tmp_path: Path) -> AsyncGenerator[Desk, None]:
    ran: list[str] = []
    shutil.copytree(initialized, tmp_path / "data")
    local = runtime(tmp_path / "data", ran)
    await local.open()
    try:
        await local.host.start()
        assert await local.host.admit(local.application.artifact)
        yield Desk(local, ran)
    finally:
        await local.aclose()


async def test_the_seeded_row_lets_reviewers_decide_and_nobody_else(desk: Desk) -> None:
    """Cases 1, 2, 5 and 8, and an id the caller cannot read."""
    hers = await desk.submitted("alex")
    assert await desk.decide("blake", hers) is None
    for outsider in OUTSIDERS:
        own = await desk.submitted(outsider)
        assert await desk.decide(outsider, own) == "not_entitled"
    missing = {"revision": "r", "decision": "approved"}
    assert await desk.decide("blake", missing) == "resource_required"

    desk.grant("person", "drew", "*", "allow", None)
    theirs = await desk.submitted("casey")
    assert await desk.decide("drew", theirs) == "not_entitled"  # hidden from drew
    assert await desk.decide("drew", {**theirs, "id": "none"}) == "not_entitled"


async def test_rows_take_effect_at_the_next_call(desk: Desk) -> None:
    """Case 3: an exclusion holds for one person on one request. Expired rows are ignored."""
    first, second = await desk.submitted("alex"), await desk.submitted("casey")
    desk.grant("person", "blake", str(first["id"]), "deny", None)
    desk.grant("person", "blake", str(second["id"]), "deny", "2001-01-01T00:00:00Z")
    assert await desk.decide("blake", first) == "excluded"
    assert await desk.decide("blake", second) is None
    with desk.batch() as db:
        db.execute("DELETE FROM approval_app.entitlements")
    assert await desk.decide("blake", first) == "not_entitled"
    desk.grant("person", "blake", "*", "allow", "2001-01-01T00:00:00Z")
    assert await desk.decide("blake", first) == "not_entitled"
    desk.grant("person", "blake", "*", "allow", "2999-01-01T00:00:00Z")
    assert await desk.decide("blake", first) is None


async def test_a_failing_row_read_refuses_and_stops_the_start(desk: Desk) -> None:
    """Case 4."""
    request = await desk.submitted("alex")
    with psycopg.connect(desk.local.tables.server.get_uri()) as db:
        db.execute("REVOKE SELECT ON approval_app.entitlements FROM approval_batch")
    assert await desk.decide("blake", request) == "entitlement_unavailable"
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await desk.local.tables.entitlement_rows("entitlements", (), ())
    frames = [
        json.loads(line)
        for line in (desk.local.settings.data / "audit.jsonl").read_text().splitlines()
    ]
    refused = [f for f in frames if f.get("code") == "entitlement_unavailable"]
    assert refused and all(str(request["id"]) in json.dumps(f) for f in refused)


async def test_every_read_of_the_check_belongs_to_a_span(desk: Desk) -> None:
    assert await desk.decide("blake", await desk.submitted("alex")) is None
    data = desk.local.settings.data
    spans, frames = (
        [json.loads(line) for line in (data / name).read_text().splitlines()]
        for name in ("spans.jsonl", "audit.jsonl")
    )
    known = {span["span_id"]: span["name"] for span in spans}
    reads = [span for span in spans if span["name"] == "database"]
    assert reads and {known.get(s["parent_id"]) for s in reads} <= {
        "operation",
        "startup",
    }
    # The last frame names the decision's own span; the first is captured before there is one.
    (decided,) = {
        f["trace_id"] for f in frames if f["operation"] == "decide" and "trace_id" in f
    }
    assert any(s["trace_id"] == decided for s in reads)


async def test_a_browser_call_is_decided_by_the_rows_alone(desk: Desk) -> None:
    """Case 9."""
    own = await desk.submitted("drew")
    transport = httpx.ASGITransport(desk.local.app(), client=("127.0.0.1", 1))
    cookies = {"batten_local": desk.local.identities.login("drew") or ""}
    async with httpx.AsyncClient(
        transport=transport, base_url=ORIGIN, cookies=cookies
    ) as http:
        answer = await http.post(
            "/api/operations/decide",
            json={"inputs": own, "key": "f" * 32},
            headers={"origin": ORIGIN},
        )
    assert answer.json()["code"] == "not_entitled", answer.text
    assert "decide" not in desk.ran
