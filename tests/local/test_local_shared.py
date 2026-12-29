from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, LiteralString

import psycopg
import pytest
from _stream import free_port
from batten.asgi import AppListing
from batten.contracts import (
    ArtifactRef,
    InstalledPerson,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local import LocalApplication, LocalRuntime, LocalSettings
from batten.tables import TablePort
from batten.tables.execution import TableExecution
from batten.umf_postgres.local import _local_shared
from batten.umf_postgres.signing import LOCAL
from shared_person_model import CONFIGURATION, model
from shared_requests import SharedRequests, assets
from shared_requests import application as shared_requests

pytestmark = pytest.mark.integration

OPERATIONS = (Operation("add_note", True), Operation("list_notes", False))
CALLS = ["add_note", "list_notes", "tables.add_note", "tables.list_notes"]
PEOPLE: dict[str, dict[str, object]] = {
    name: {"profile": {"name": name.title()}, "operations": CALLS}
    for name in ("ana", "ben")
}
GIVEN: list[Mapping[str, InstalledPerson]] = []
DATABASE = {k: v for k, v in CONFIGURATION.items() if not k.startswith("identity")}


def execution(
    tables: TablePort, subjects: Mapping[str, InstalledPerson]
) -> TableExecution:
    GIVEN.append(subjects)
    return TableExecution(tables, OPERATIONS)


def application(root: Path, people: Mapping[str, Mapping[str, object]]) -> Any:
    source = root / "notebook.umf.json"
    if not source.exists():
        source.write_text(json.dumps(model()))
        (root / "web").mkdir()
        (root / "web/index.html").write_text("<!doctype html><title>Notebook</title>")
    return LocalApplication(
        AppListing("notebook", "Notebook", "Fabricated notes", "app.svg"),
        ArtifactRef("NB-001", hashlib.sha256(source.read_bytes()).hexdigest()),
        source,
        root / "web",
        OPERATIONS,
        people,
        {subject: "notebook_" + subject for subject in people},
        {},
        dict(DATABASE),
        execution,
    )


def runtime(
    data: Path, people: Mapping[str, Mapping[str, object]] = PEOPLE
) -> LocalRuntime:
    settings = LocalSettings(data, free_port(), 4, 60.0, 65536, 16, 600.0)
    return LocalRuntime(application(data.parent, people), settings)


@pytest.fixture(scope="module")
def initialized(tmp_path_factory: pytest.TempPathFactory) -> Path:
    data = tmp_path_factory.mktemp("notebook") / "data"

    async def initialize() -> None:
        local = runtime(data)
        try:
            await local.initialize(shared=True)
        finally:
            await local.aclose()

    asyncio.run(initialize())
    return data


@dataclass
class Opened:
    local: LocalRuntime
    keys: int = 0

    def server(self) -> str:
        return self.local.tables.server.get_uri()

    async def call(self, who: str, operation: str, **inputs: str) -> OperationOutcome:
        identities = self.local.identities
        actor = identities.resolve(identities.login(who))
        assert actor is not None
        self.keys += 1
        mutation = operation == "add_note"
        return await self.local.host.invoke(
            OperationCall(
                operation,
                {name: {"string": value} for name, value in inputs.items()},
                actor,
                f"{self.keys:032x}" if mutation else None,
            )
        )

    async def add(self, who: str, note: str) -> OperationOutcome:
        owner = self.local.identities.ids[who]
        return await self.call(
            who, "add_note", note_id=note, note_owner=owner, note_body="fabricated"
        )

    async def notes(self, who: str) -> list[str]:
        found = await self.call(who, "list_notes")
        assert found.status == "succeeded", found
        rows: Any = found.result["rows"]
        return [row["note_id"] for row in rows]


async def opened(
    data: Path, people: Mapping[str, Mapping[str, object]] = PEOPLE
) -> AsyncGenerator[Opened, None]:
    local = runtime(data, people)
    await local.open()
    try:
        await local.host.start()
        assert await local.host.admit(local.application.artifact)
        yield Opened(local)
    finally:
        await local.aclose()


@pytest.fixture
def data(initialized: Path, tmp_path: Path) -> Path:
    shutil.copytree(initialized, tmp_path / "data")
    return tmp_path / "data"


def deployment(data: Path) -> dict[str, Any]:
    return json.loads((data / "deployment.json").read_text())


def rows(server: str, query: LiteralString) -> list[tuple[Any, ...]]:
    with psycopg.connect(server) as db:
        return db.execute(query).fetchall()


def test_the_shared_directory_names_nobody_and_keeps_its_key_owner_only(
    initialized: Path,
) -> None:
    installed = deployment(initialized)
    assert installed["people"] == {}
    assert installed["permanentIds"] == {}
    configuration = installed["bundle"]["configuration"]
    assert configuration["identityProfile"] == "umf.signed-identity/0.1"
    assert configuration["identityHostLogin"] == "batten_tables_host"
    key = initialized / "identity-key"
    assert key.stat().st_mode & 0o777 == 0o600
    assert key.read_text().count(".") == 1


async def test_a_shared_directory_hands_the_execution_no_installed_people(
    data: Path,
) -> None:
    async for found in opened(data):
        local = found.local
        assert local.person_id("ana") == local.identities.ids["ana"]
        assert local.person_id("nobody") is None
        assert dict(GIVEN[-1]) == {}
        assert LOCAL.fullmatch(str(local.person_id("ben")))


async def test_each_person_signs_as_their_own_id_and_sees_only_their_notes(
    data: Path,
) -> None:
    async for found in opened(data):
        ids = found.local.identities.ids
        assert set(ids) == {"ana", "ben"}
        assert all(LOCAL.fullmatch(value) for value in ids.values())
        assert len(set(ids.values())) == 2
        assert (await found.add("ana", "a1")).status == "succeeded"
        assert (await found.add("ben", "b1")).status == "succeeded"
        assert await found.notes("ana") == ["a1"]
        assert await found.notes("ben") == ["b1"]
        forged = await found.call(
            "ana",
            "add_note",
            note_id="a2",
            note_owner=ids["ben"],
            note_body="fabricated",
        )
        assert forged.status != "succeeded"
        assert await found.notes("ben") == ["b1"]
    assert deployment(data)["permanentIds"] == ids


async def test_a_development_identity_added_after_init_is_served_on_its_first_call(
    data: Path,
) -> None:
    async for found in opened(data):
        assert (await found.add("ana", "a1")).status == "succeeded"
        first = dict(found.local.identities.ids)
    more = {**PEOPLE, "cy": {"profile": {"name": "Cy"}, "operations": CALLS}}
    async for found in opened(data, more):
        ids = found.local.identities.ids
        assert {k: ids[k] for k in first} == first
        assert (await found.add("cy", "c1")).status == "succeeded"
        assert await found.notes("cy") == ["c1"]
        assert await found.notes("ana") == ["a1"]


async def test_the_first_admission_is_recorded_once_with_its_audit_frame(
    data: Path,
) -> None:
    async for found in opened(data):
        await found.notes("ana")
        await found.notes("ana")
        ana = found.local.identities.ids["ana"]
        seen = rows(
            found.server(),
            "SELECT subject, path FROM batten_store.people_seen ORDER BY subject",
        )
        audited = rows(
            found.server(),
            "SELECT frame->'attributes'->>'subject' FROM batten_store.audit_events"
            " WHERE operation = 'identity:first_admission'",
        )
    assert seen == [(ana, "development")]
    assert audited == [(ana,)]


async def test_a_key_file_others_may_read_stops_the_start(data: Path) -> None:
    os.chmod(data / "identity-key", 0o640)
    local = runtime(data)
    try:
        with pytest.raises(ValueError, match="owner only"):
            await local.open()
    finally:
        await local.aclose()


async def test_the_host_login_cannot_read_the_key(data: Path) -> None:
    async for found in opened(data):
        conninfo = found.local.tables.conninfo("batten_tables_host")
        with psycopg.connect(conninfo) as db, pytest.raises(psycopg.Error):
            db.execute("SELECT key FROM notebook_app.umf_identity_keys")


async def test_a_shared_configuration_needs_the_flag(tmp_path: Path) -> None:
    local = runtime(tmp_path / "data")
    local.application.database.update(identityProfile="umf.signed-identity/0.1")
    with pytest.raises(ValueError, match="initialize it shared"):
        await local.initialize()
    assert not (tmp_path / "data").exists()


async def test_group_roles_are_refused_on_a_shared_directory(tmp_path: Path) -> None:
    local = runtime(tmp_path / "data")
    local.application.database["groupRoles"] = {"editors": "notebook_editors"}
    with pytest.raises(ValueError, match="group roles"):
        await local.initialize(shared=True)
    assert not (tmp_path / "data").exists()


async def test_a_per_person_directory_is_untouched_without_the_flag(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    hooks = SharedRequests()
    given = shared_requests(hooks, assets(tmp_path / "assets"), allowed=False)
    settings = LocalSettings(data, free_port(), 4, 60.0, 65536, 16, 600.0)
    local = LocalRuntime(given, settings)
    try:
        await local.initialize()
    finally:
        await local.aclose()
    local = LocalRuntime(given, settings)
    await local.open()
    try:
        assert not local.tables.shared
        assert local.identities.first_admissions is None
        server = local.tables.server.get_uri()
        assert rows(server, "SELECT to_regnamespace('batten_store')::text") == [(None,)]
    finally:
        await local.aclose()
    before = (data / "deployment.json").read_bytes()
    with pytest.raises(ValueError, match="already exists"):
        await LocalRuntime(given, settings).initialize(shared=True)
    assert (data / "deployment.json").read_bytes() == before
    assert not (data / "identity-key").exists()


async def test_a_first_admission_that_cannot_be_written_refuses_the_call(
    data: Path,
) -> None:
    async for found in opened(data):
        with psycopg.connect(found.server(), autocommit=True) as db:
            db.execute("REVOKE INSERT ON batten_store.people_seen FROM PUBLIC")
            db.execute(
                "REVOKE INSERT ON batten_store.people_seen FROM batten_store_runtime"
            )
        refused = await found.add("ana", "a1")
        assert refused.status == "denied", refused
        seen = "SELECT count(*) FROM batten_store.people_seen"
        assert rows(found.server(), seen) == [(0,)]
        assert rows(found.server(), "SELECT count(*) FROM notebook_app.note") == [(0,)]


async def test_another_installations_key_file_is_called_a_wrong_key(data: Path) -> None:
    key = data / "identity-key"
    key.write_text("other." + "A" * 43)
    local = runtime(data)
    try:
        with pytest.raises(ValueError, match="not one of the installation's"):
            await local.open()
    finally:
        await local.aclose()


@pytest.mark.parametrize("how", ["owner", "link"])
async def test_a_key_file_of_another_user_or_behind_a_link_stops_the_start(
    data: Path, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = data / "identity-key"
    if how == "owner":
        other = os.getuid() + 1
        monkeypatch.setattr(_local_shared.os, "getuid", lambda: other)
    else:
        moved = data / "moved-key"
        key.rename(moved)
        key.symlink_to(moved)
    local = runtime(data)
    try:
        with pytest.raises(ValueError, match="owner only"):
            await local.open()
    finally:
        await local.aclose()


@pytest.mark.parametrize(
    "privilege", ["SELECT", "TRUNCATE", "SELECT (outer_pad)", "UPDATE (key_id)"]
)
async def test_a_host_login_that_can_reach_the_key_table_stops_the_start(
    data: Path, privilege: LiteralString
) -> None:
    async for found in opened(data):
        with psycopg.connect(found.server(), autocommit=True) as db:
            db.execute(
                "GRANT "
                + privilege
                + " ON notebook_app.umf_identity_keys TO batten_tables_host"
            )
    local = runtime(data)
    try:
        with pytest.raises(ValueError, match="can reach the identity keys"):
            await local.open()
    finally:
        await local.aclose()
