"""SD-042 slice 1 on the approval desk, against real PostgreSQL 18: grants name the permanent
person id on a per-person installation, and the host names it for every fixture person."""

from __future__ import annotations

import asyncio
import re
import shutil
from collections.abc import AsyncGenerator, Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from approval_desk.cli import application
from approval_desk.operations import ApprovalOperations
from batten.contracts import (
    Execution,
    InstalledPerson,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local import LocalApplication, LocalRuntime, LocalSettings
from batten.tables import TablePort
from test_desk_entitlements import ASSETS, MODEL, Desk

pytestmark = pytest.mark.integration

LOCAL_ID = re.compile(r"local:[0-9a-f]{32}")


class Seen:
    def __init__(self) -> None:
        self.maps: list[Mapping[str, InstalledPerson]] = []
        self.person_ids: list[str | None] = []


async def decided(desk: Desk, who: str, request: Mapping[str, object]) -> str | None:
    return (await desk.call(who, "decide", **request)).code


def definition(seen: Seen) -> LocalApplication:
    class Recording(ApprovalOperations):
        async def invoke(
            self, call: OperationCall, page_size: int | None = None
        ) -> OperationOutcome:
            seen.person_ids.append(call.person_id)
            return await super().invoke(call, page_size)

    def execution(
        tables: TablePort, people: Mapping[str, InstalledPerson]
    ) -> Execution:
        seen.maps.append(people)
        return Recording(tables, people)

    return replace(application(MODEL, ASSETS), execution=execution)


def runtime(
    data: Path, seen: Seen, given: LocalApplication | None = None
) -> LocalRuntime:
    settings = LocalSettings(data, 8832, 4, 60.0, 65536, 16, 600.0)
    return LocalRuntime(given or definition(seen), settings)


@pytest.fixture(scope="module")
def initialized(tmp_path_factory: pytest.TempPathFactory) -> Path:
    data = tmp_path_factory.mktemp("ids") / "data"

    async def initialize() -> None:
        local = runtime(data, Seen())
        try:
            await local.initialize()
        finally:
            await local.aclose()

    asyncio.run(initialize())
    return data


@pytest.fixture
async def opened(
    initialized: Path, tmp_path: Path
) -> AsyncGenerator[tuple[Desk, Seen], None]:
    shutil.copytree(initialized, tmp_path / "data")
    seen = Seen()
    local = runtime(tmp_path / "data", seen)
    await local.open()
    try:
        await local.host.start()
        assert await local.host.admit(local.application.artifact)
        yield Desk(local, []), seen
    finally:
        await local.aclose()


async def test_the_host_names_every_fixture_person_and_keeps_the_ids(
    opened: tuple[Desk, Seen], tmp_path: Path
) -> None:
    desk, seen = opened
    local = desk.local
    ids = {login: local.person_id(login) for login in local.application.people}
    assert all(LOCAL_ID.fullmatch(str(found)) for found in ids.values())
    assert len(set(ids.values())) == len(ids)
    assert local.person_id("nobody") is None
    (given,) = seen.maps
    assert {role: (p.id, p.login) for role, p in given.items()} == {
        role: (ids[login], login)
        for login, role in local.application.native_people.items()
    }
    await local.aclose()
    again = runtime(tmp_path / "data", Seen())
    await again.open()
    try:
        assert {login: again.person_id(login) for login in ids} == ids
    finally:
        await again.aclose()


async def test_a_call_carries_the_permanent_id_on_a_per_person_installation(
    opened: tuple[Desk, Seen],
) -> None:
    desk, seen = opened
    assert (await desk.call("alex", "list")).status == "succeeded"
    assert seen.person_ids == [desk.local.person_id("alex")]


async def test_a_grant_names_the_id_and_a_login_refuses_the_resource(
    opened: tuple[Desk, Seen],
) -> None:
    desk, _ = opened
    request = await desk.submitted("alex")
    desk.grant("person", "blake", str(request["id"]), "deny", None)
    assert await decided(desk, "blake", request) == "excluded"
    with desk.batch() as db:
        db.execute(
            "DELETE FROM approval_app.entitlements WHERE subject_kind = 'person'"
        )
    for subject in ("casey", "fabricated:casey", "user:casey@example.org"):
        with desk.batch() as db:
            db.execute(
                "INSERT INTO approval_app.entitlements (id, subject_kind, subject, action,"
                " resource_kind, resource_id, effect) VALUES"
                " (gen_random_uuid()::text, 'person', %s, 'decide', 'request', '*', 'deny')",
                (subject,),
            )
        assert await decided(desk, "blake", request) == "entitlement_unavailable"
        with desk.batch() as db:
            db.execute(
                "DELETE FROM approval_app.entitlements WHERE subject = %s", (subject,)
            )
    assert await decided(desk, "blake", request) is None


async def test_a_well_formed_id_of_nobody_is_stored_and_matches_nobody(
    opened: tuple[Desk, Seen],
) -> None:
    desk, _ = opened
    request = await desk.submitted("alex")
    with desk.batch() as db:
        db.execute(
            "INSERT INTO approval_app.entitlements (id, subject_kind, subject, action,"
            " resource_kind, resource_id, effect) VALUES"
            " (gen_random_uuid()::text, 'person', 'workspace-user:99', 'decide',"
            " 'request', '*', 'deny')"
        )
    assert await decided(desk, "blake", request) is None


async def test_the_start_refuses_a_login_keyed_person_row_and_names_the_count(
    opened: tuple[Desk, Seen], tmp_path: Path
) -> None:
    desk, _ = opened
    with desk.batch() as db:
        for number in ("r1", "r2"):
            db.execute(
                "INSERT INTO approval_app.entitlements (id, subject_kind, subject, action,"
                " resource_kind, resource_id, effect) VALUES"
                " (%s, 'person', 'casey', 'decide', 'request', '*', 'allow')",
                (number,),
            )
    await desk.local.aclose()
    again = runtime(tmp_path / "data", Seen())
    with pytest.raises(ValueError, match=r"2 person row\(s\) of entitlements"):
        await again.open()
    await again.aclose()
