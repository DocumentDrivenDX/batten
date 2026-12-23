"""An invited person on the local host's shared table installation (SD-035 3.8), with the fabricated
notebook, against local PostgreSQL 18: Dana, from outside, joins by a link after `init` and reads
and writes only her own notes on her first call, signed as her `invited:` id, beside development
identities who see only theirs."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, LiteralString, cast

import httpx2 as httpx
import psycopg
import pytest
from _stream import free_port, serving
from batten.contracts import INVITED_PERSON, OperationCall, OperationOutcome
from batten.hosting.local import LocalInvitations, LocalRuntime, LocalSettings
from batten.hosting.local._invited import local_plan
from shared_notebook import ALLOWED, Hooks, application, grant

integration = pytest.mark.integration


def runtime(data: Path, hooks: Hooks) -> LocalRuntime:
    settings = LocalSettings(data, free_port(), 4, 60.0, 65536, 16, 600.0)
    return LocalRuntime(application(hooks, data.parent), settings)


@pytest.fixture(scope="module")
def initialized(tmp_path_factory: pytest.TempPathFactory) -> Path:
    data = tmp_path_factory.mktemp("invited-notebook") / "data"

    async def initialize() -> None:
        local = runtime(data, Hooks())
        try:
            await local.initialize(shared=True)
        finally:
            await local.aclose()

    asyncio.run(initialize())
    return data


@dataclass
class Opened:
    local: LocalRuntime
    hooks: Hooks
    keys: int = 0

    def server(self) -> str:
        return self.local.tables.server.get_uri()

    def key(self) -> str:
        self.keys += 1
        return f"{self.keys:032x}"

    async def call(self, who: str, operation: str, **inputs: Any) -> OperationOutcome:
        identities = self.local.identities
        actor = identities.resolve(identities.login(who))
        assert actor is not None
        key, host = self.key(), self.local.host
        given = key if operation in {"add_note", "invite"} else None
        scope = await host.open_scope(actor, key)
        try:
            return await host.invoke(
                OperationCall(operation, inputs, actor, given, scope=scope)
            )
        finally:
            await host.close_scope(scope)

    async def add(self, who: str, note: str) -> OperationOutcome:
        return await self.call(
            who,
            "add_note",
            **note_inputs(note, self.local.identities.ids[who]),
        )

    async def notes(self, who: str) -> list[str]:
        found = await self.call(who, "list_notes")
        assert found.status == "succeeded", found
        rows: Any = found.result["rows"]
        return [row["note_id"] for row in rows]


def note_inputs(note: str, owner: str) -> dict[str, object]:
    values = {"note_id": note, "note_owner": owner, "note_body": "fabricated"}
    return {name: {"string": value} for name, value in values.items()}


@pytest.fixture
async def opened(initialized: Path, tmp_path: Path) -> AsyncGenerator[Opened, None]:
    shutil.copytree(initialized, tmp_path / "data")
    hooks = Hooks()
    local = runtime(tmp_path / "data", hooks)
    await local.open()
    try:
        await local.host.start()
        assert await local.host.admit(local.application.artifact)
        yield Opened(local, hooks)
    finally:
        await local.aclose()


def client(local: LocalRuntime) -> httpx.AsyncClient:
    origin = f"http://127.0.0.1:{local.settings.port}"
    return httpx.AsyncClient(
        base_url=f"{origin}/apps/notebook/", headers={"origin": origin}
    )


def rows(server: str, query: LiteralString) -> list[tuple[Any, ...]]:
    with psycopg.connect(server) as db:
        return db.execute(query).fetchall()


async def join(found: Opened, person: httpx.AsyncClient, who: str, email: str) -> None:
    """Sign `person` in as `who` and join the notebook by Rowan's link to `email`."""
    issued = await found.call("rowan", "invite", notebook="nb1", email=email)
    assert issued.status == "succeeded", issued
    assert (await person.post("api/local-session", json={"actor": who})).is_success
    body = {"token": str(issued.result["token"]), "fields": {}}
    answer = await person.post("api/_batten/join", json=body)
    assert answer.json() == {"status": "joined"}, answer.text


@integration
async def test_an_invited_person_reads_and_writes_only_their_notes_on_their_first_call(
    opened: Opened,
) -> None:
    local = opened.local
    grant(opened.server(), "rowan", "nb1")
    assert (await opened.add("rowan", "r1")).status == "succeeded"
    assert (await opened.call("dana", "list_notes")).code == "denied"
    async with serving(local.asgi(), local.settings.port), client(local) as dana:
        await join(opened, dana, "dana", "dana@example.org")
        listed = await dana.post("api/operations/list_notes", json={"inputs": {}})
        assert listed.json()["result"]["rows"] == [], listed.text
        door = local.identities.door
        assert door is not None
        held = door.held.entry("dana")
        assert held is not None
        dana_id = str(held["key"])
        assert dana_id.startswith(INVITED_PERSON)
        assert [str(j["person"]) for j in opened.hooks.joined] == [dana_id]
        added = await dana.post(
            "api/operations/add_note",
            json={"inputs": note_inputs("d1", dana_id), "key": opened.key()},
        )
        assert added.is_success, added.text
        listed = await dana.post("api/operations/list_notes", json={"inputs": {}})
        assert [r["note_id"] for r in listed.json()["result"]["rows"]] == ["d1"]
        forged = await dana.post(
            "api/operations/add_note",
            json={
                "inputs": note_inputs("d2", local.identities.ids["rowan"]),
                "key": opened.key(),
            },
        )
        assert forged.json().get("status") != "succeeded", forged.text
        assert await opened.notes("rowan") == ["r1"]
        assert (await opened.add("sasha", "s1")).status == "succeeded"
        assert await opened.notes("sasha") == ["s1"]
    kept = json.loads((local.settings.data / "deployment.json").read_text())
    assert set(kept["permanentIds"]) == {"rowan", "sasha", "worker"}
    assert dana_id not in kept["permanentIds"].values()
    seen = rows(
        opened.server(),
        "SELECT subject, path FROM batten_store.people_seen ORDER BY path, subject",
    )
    assert sorted(seen) == sorted([
        (local.identities.ids["rowan"], "development"),
        (local.identities.ids["sasha"], "development"),
        (dana_id, "invitation"),
    ])


@pytest.mark.parametrize(
    ("grants", "refused"),
    [
        ({"tables.add_note": ["guest"]}, None),
        ({"tables.remove_note": ["guest"]}, "undeclared operation: tables.remove_note"),
        ({"tables.add_note": ["owner"]}, "undeclared roles"),
    ],
)
def test_a_grant_may_name_the_table_command_of_a_declared_operation(
    grants: dict[str, list[str]], refused: str | None, tmp_path: Path
) -> None:
    given = application(Hooks(), tmp_path)
    allowed = LocalInvitations(ALLOWED.allowance, grants)
    settings = LocalSettings(tmp_path / "data", free_port(), 4, 60.0, 65536, 16, 600.0)
    if refused is None:
        LocalRuntime(replace(given, invitations=allowed), settings)
        return
    with pytest.raises(ValueError, match=refused):
        LocalRuntime(replace(given, invitations=allowed), settings)


def test_a_grant_names_an_operation_whose_own_id_begins_with_tables(
    tmp_path: Path,
) -> None:
    given = application(Hooks(), tmp_path)
    declared = {operation.id: operation for operation in given.operations}
    odd = replace(declared["add_note"], id="tables.odd")
    entry = given.people[given.job_subject or ""]
    plan = local_plan(
        given.capability_settings,
        LocalInvitations(ALLOWED.allowance, {"tables.odd": ["guest"]}),
        roles=given.roles,
        operations={**declared, odd.id: odd},
        entitlements=given.entitlements,
        job_operations=cast(list[str], entry["operations"]),
    )
    assert plan is not None and plan.allowance is not None
