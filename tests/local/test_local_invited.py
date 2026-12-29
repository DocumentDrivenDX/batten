from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

import httpx2 as httpx
import pytest
from _stream import free_port, serving
from batten.capabilities import Context, Proceed
from batten.contracts import Actor, Operation, OperationCall, OperationOutcome
from batten.hosting.invited import InvitedDoor
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.hosting.local._invited import LocalPeople
from shared_requests import PEOPLE, SharedRequests, application, assets, grant

integration = pytest.mark.integration


def runtime(data: Path, hooks: SharedRequests, *, allowed: bool = True) -> LocalRuntime:
    given = application(hooks, assets(data.parent / "assets"), allowed=allowed)
    settings = LocalSettings(data, free_port(), 4, 60.0, 65536, 16, 600.0)
    return LocalRuntime(given, settings)


@pytest.fixture(scope="module")
def initialized(tmp_path_factory: pytest.TempPathFactory) -> Path:
    data = tmp_path_factory.mktemp("shared") / "data"

    async def initialize() -> None:
        local = runtime(data, SharedRequests())
        try:
            await local.initialize()
        finally:
            await local.aclose()

    asyncio.run(initialize())
    return data


@dataclass
class Opened:
    local: LocalRuntime
    hooks: SharedRequests
    keys: int = 0

    @property
    def server(self) -> str:
        return self.local.tables.server.get_uri()

    async def call(
        self, who: str, operation: str, **inputs: object
    ) -> OperationOutcome:
        identities = self.local.identities
        actor = identities.resolve(identities.login(who))
        assert actor is not None
        self.keys += 1
        key = f"{self.keys:032x}"
        host = self.local.host
        scope = await host.open_scope(actor, key)
        try:
            return await host.invoke(
                OperationCall(operation, inputs, actor, key, scope=scope)
            )
        finally:
            await host.close_scope(scope)


async def opened(
    initialized: Path, tmp_path: Path, *, allowed: bool = True
) -> AsyncGenerator[Opened, None]:
    shutil.copytree(initialized, tmp_path / "data")
    hooks = SharedRequests()
    local = runtime(tmp_path / "data", hooks, allowed=allowed)
    await local.open()
    hooks.server = lambda: local.tables.server.get_uri()
    try:
        await local.host.start()
        assert await local.host.admit(local.application.artifact)
        yield Opened(local, hooks)
    finally:
        await local.aclose()


@pytest.fixture
async def shared(initialized: Path, tmp_path: Path) -> AsyncGenerator[Opened, None]:
    async for found in opened(initialized, tmp_path):
        yield found


@pytest.fixture
async def closed(initialized: Path, tmp_path: Path) -> AsyncGenerator[Opened, None]:
    async for found in opened(initialized, tmp_path, allowed=False):
        yield found


def client(local: LocalRuntime) -> httpx.AsyncClient:
    origin = f"http://127.0.0.1:{local.settings.port}"
    return httpx.AsyncClient(
        base_url=f"{origin}/apps/shared-requests/", headers={"origin": origin}
    )


def frames(local: LocalRuntime) -> list[dict[str, object]]:
    lines = (local.settings.data / "audit.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


@integration
async def test_an_outside_person_joins_and_decides_only_the_invited_request(
    shared: Opened,
) -> None:
    local = shared.local
    grant(shared.server, shared.local.person_id("rowan") or "", "*", "*")
    issued = await shared.call(
        "rowan", "invite", request="r1", email="dana@example.org"
    )
    assert issued.status == "succeeded", issued
    token = str(issued.result["token"])
    assert (await shared.call("dana", "decide", id="r1")).code == "denied"

    async with serving(local.asgi(), local.settings.port), client(local) as dana:
        assert (await dana.post("api/local-session", json={"actor": "dana"})).is_success
        shown = await dana.get("_batten/join")
        assert shown.status_code == 200
        assert 'src="/apps/shared-requests/_batten/join.js"' in shown.text
        code = (await dana.get("_batten/join.js")).text
        assert (
            '"/apps/shared-requests/api/_batten/join"' in code
            and '"/apps/shared-requests/"' in code
        )
        joined = await dana.post(
            "api/_batten/join", json={"token": token, "fields": {}}
        )
        assert joined.json() == {"status": "joined"}, joined.text
        opened = await dana.post("api/operations/decide", json={"inputs": {"id": "r1"}})
        assert opened.json()["result"] == {"id": "r1"}, opened.text
        other = await dana.post("api/operations/decide", json={"inputs": {"id": "r2"}})
        assert other.json()["code"] == "not_entitled"
        invite = await dana.post(
            "api/operations/invite", json={"inputs": {"request": "r1"}}
        )
        assert invite.status_code == 403

    (given,) = shared.hooks.joined
    assert given["role"] == "guest" and given["scope_id"] == "r1"
    assert str(given["person"]).startswith("invited:")
    admitted = [f for f in frames(local) if f.get("operation") == "identity:admitted"]
    assert any("invitation=" in json.dumps(f) for f in admitted)


@integration
async def test_a_joined_that_fails_is_logged_and_run_again_at_the_next_read(
    shared: Opened, caplog: pytest.LogCaptureFixture
) -> None:
    local, hooks = shared.local, shared.hooks
    grant(shared.server, shared.local.person_id("rowan") or "", "*", "*")
    issued = await shared.call(
        "rowan", "invite", request="r1", email="dana@example.org"
    )
    hooks.refusing = True
    with caplog.at_level("WARNING", "batten.hosting.local"):
        async with serving(local.asgi(), local.settings.port), client(local) as dana:
            assert (
                await dana.post("api/local-session", json={"actor": "dana"})
            ).is_success
            body = {"token": str(issued.result["token"]), "fields": {}}
            assert (await dana.post("api/_batten/join", json=body)).is_success
            refused = await dana.post(
                "api/operations/decide", json={"inputs": {"id": "r1"}}
            )
            assert refused.json()["code"] == "not_entitled"
            assert len(hooks.joined) == 1
            assert "joined ended failed (joined_refused)" in caplog.text
            assert "dana" not in caplog.text and "invited:" not in caplog.text
            hooks.refusing = False
            door = local.identities.door
            assert door is not None
            door.held.clear()
            decided = await dana.post(
                "api/operations/decide", json={"inputs": {"id": "r1"}}
            )
            assert decided.json()["result"] == {"id": "r1"}, decided.text
    assert len(hooks.joined) == 2 and hooks.joined[0] == hooks.joined[1]


@integration
async def test_another_outside_person_cannot_use_the_link(shared: Opened) -> None:
    local = shared.local
    grant(shared.server, shared.local.person_id("rowan") or "", "*", "*")
    issued = await shared.call(
        "rowan", "invite", request="r1", email="dana@example.org"
    )
    token = str(issued.result["token"])
    async with serving(local.asgi(), local.settings.port), client(local) as eli:
        assert (await eli.post("api/local-session", json={"actor": "eli"})).is_success
        refused = await eli.post(
            "api/_batten/join", json={"token": token, "fields": {}}
        )
        assert refused.status_code == 403
        bad = await eli.post("api/_batten/join", json={"token": "x.y", "fields": {}})
        assert bad.status_code == 403
        opened = await eli.post("api/operations/decide", json={"inputs": {"id": "r1"}})
        assert opened.status_code == 403
    assert shared.hooks.joined == []


@integration
async def test_a_person_on_the_roster_is_not_given_a_second_id(shared: Opened) -> None:
    local = shared.local
    grant(shared.server, shared.local.person_id("rowan") or "", "*", "*")
    issued = await shared.call("rowan", "invite", request="r1", uses=2)
    token = str(issued.result["token"])
    async with serving(local.asgi(), local.settings.port), client(local) as rowan:
        assert (
            await rowan.post("api/local-session", json={"actor": "rowan"})
        ).is_success
        refused = await rowan.post(
            "api/_batten/join", json={"token": token, "fields": {}}
        )
        assert refused.status_code == 403
    assert shared.hooks.joined == []


@integration
async def test_a_join_without_a_session_is_refused(shared: Opened) -> None:
    local = shared.local
    grant(shared.server, shared.local.person_id("rowan") or "", "*", "*")
    issued = await shared.call("rowan", "invite", request="r1", uses=2)
    body = {"token": str(issued.result["token"]), "fields": {}}
    async with serving(local.asgi(), local.settings.port), client(local) as nobody:
        found = await nobody.post("api/_batten/join", json=body)
        assert found.status_code == 403
        assert (
            await nobody.post("api/local-session", json={"actor": "dana"})
        ).is_success
        origin = {"origin": "http://127.0.0.1:1"}
        foreign = await nobody.post("api/_batten/join", json=body, headers=origin)
        assert foreign.status_code == 403
    assert shared.hooks.joined == []


@integration
async def test_without_the_allowance_nobody_is_invited(closed: Opened) -> None:
    local = closed.local
    grant(closed.server, closed.local.person_id("rowan") or "", "*", "*")
    refused = await closed.call(
        "rowan", "invite", request="r1", email="dana@example.org"
    )
    assert refused.code == "not_enabled"
    assert (await closed.call("dana", "decide", id="r1")).code == "denied"
    async with serving(local.asgi(), local.settings.port), client(local) as dana:
        assert (await dana.post("api/local-session", json={"actor": "dana"})).is_success
        assert (await dana.get("_batten/join")).status_code == 404
        posted = await dana.post("api/_batten/join", json={"token": "a.b"})
        assert posted.status_code in {403, 404}
    assert closed.hooks.joined == []


def test_the_start_refuses_a_worker_that_may_not_call_joined(tmp_path: Path) -> None:
    given = application(SharedRequests(), assets(tmp_path / "assets"))
    people = {**PEOPLE, "worker": {"profile": {"name": "Worker"}, "operations": []}}
    settings = LocalSettings(tmp_path / "data", free_port(), 4, 60.0, 65536, 16, 600.0)
    with pytest.raises(ValueError, match="may not call `joined`"):
        LocalRuntime(replace(given, people=people), settings)
    LocalRuntime(replace(given, people=people, invitations=None), settings)


class Held:
    def __init__(self, entry: dict[str, object]) -> None:
        self.entry = lambda subject: entry if subject == "ana" else None


class Door:
    held = Held({"key": "invited:1", "roles": ["guest"]})

    async def admit(self, actor: Actor) -> str | None:
        return None


async def test_an_admitted_outside_person_holds_what_their_roles_give() -> None:
    entry = {"profile": {}, "outside": True, "email": "a@example.org", "operations": []}
    people = LocalPeople(
        {"ana": entry, "rowan": PEOPLE["rowan"]},
        max_sessions=4,
        ttl_seconds=60.0,
        roles=("member",),
    )
    actor = people.resolve(people.login("ana"))
    assert actor is not None
    assert not await people.check(actor, "decide")
    assert people.permanent_id(actor) is None
    people.door = cast(InvitedDoor, Door())
    people.grants = {"decide": frozenset({"guest"})}
    assert await people.check(actor, "decide")
    assert not await people.check(actor, "invite")
    assert not people.can("ana", "decide")
    assert people.permanent_id(actor) == "invited:1"
    assert people.entry("ana") == {"key": "invited:1", "roles": ["guest"]}
    rowan = people.resolve(people.login("rowan"))
    assert rowan is not None and people.permanent_id(rowan) is None
    people.ids = {"rowan": "local:" + "a" * 32}
    assert people.permanent_id(rowan) == "local:" + "a" * 32
    people.revoke("ana")
    assert people.entry("ana") is None and not await people.check(actor, "decide")


def test_an_outside_person_belongs_to_no_group(tmp_path: Path) -> None:
    given = application(SharedRequests(), assets(tmp_path / "assets"))
    settings = LocalSettings(tmp_path / "data", free_port(), 4, 60.0, 65536, 16, 600.0)
    with pytest.raises(ValueError, match="belongs to no group"):
        LocalRuntime(replace(given, memberships={"reviewers": ["dana"]}), settings)


FIND = Operation("find", False)


async def find(
    call: OperationCall, context: Context, proceed: Proceed
) -> OperationOutcome:
    found = await context.directory().find_user_identities(str(call.inputs["text"]))
    people = [p.subject for p in found.items]
    return OperationOutcome("succeeded", call.key or "", {"people": people})


async def test_outside_people_are_not_in_the_directory_or_the_audiences(
    tmp_path: Path,
) -> None:
    given = application(SharedRequests(), assets(tmp_path / "assets"))
    (tmp_path / "data").mkdir()
    rowan = {**PEOPLE["rowan"], "operations": ["find"], "directory": "all"}
    declared = {
        **given.capability_settings,
        "directory": {"read": ["people"]},
        "realtime": {"channels": [{"id": "news", "payload": "notice"}]},
    }
    local = LocalRuntime(
        replace(
            given,
            operations=(*given.operations, FIND),
            people={**PEOPLE, "rowan": rowan},
            capability_settings=declared,
            hooks={**given.hooks, "find": find},
        ),
        LocalSettings(tmp_path / "data", free_port(), 4, 60.0, 65536, 16, 600.0),
    )
    actor = local.identities.resolve(local.identities.login("rowan"))
    assert actor is not None
    broker = local._broker
    assert broker is not None
    async with local.host:
        assert await local.host.admit(local.application.artifact)
        for text, people in (("Dana", []), ("Eli", []), ("Rowan", ["rowan"])):
            call = OperationCall("find", {"text": text}, actor)
            found = await local.host.invoke_scoped(call)
            assert found.result == {"people": people}, found
        assert await broker.permitted("news", "rowan")
        assert not await broker.permitted("news", "dana")


def test_an_allowance_needs_declared_invitations(tmp_path: Path) -> None:
    given = application(SharedRequests(), assets(tmp_path / "assets"))
    settings = LocalSettings(tmp_path / "data", free_port(), 4, 60.0, 65536, 16, 600.0)
    with pytest.raises(ValueError, match="needs declared invitations"):
        LocalRuntime(replace(given, capability_settings={}), settings)


@pytest.mark.parametrize(
    "entry",
    [
        {"profile": {}, "outside": True, "operations": []},
        {
            "profile": {},
            "outside": True,
            "email": "a@example.org",
            "operations": ["decide"],
        },
        {
            "profile": {},
            "outside": True,
            "email": "a@example.org",
            "roles": [],
            "operations": [],
        },
        {"profile": {}, "outside": "yes", "email": "a@example.org", "operations": []},
    ],
)
def test_an_outside_person_holds_nothing_of_their_own(entry: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        LocalPeople({"ana": entry}, max_sessions=1, ttl_seconds=1.0)


def test_the_permanent_id_is_one_rule_for_the_runtime_and_the_signer() -> None:
    from batten.hosting.local._shared import signed

    entry = {"profile": {}, "outside": True, "email": "a@example.org", "operations": []}
    people = LocalPeople(
        {"ana": entry, "rowan": PEOPLE["rowan"]},
        max_sessions=4,
        ttl_seconds=60.0,
        roles=("member",),
    )
    rowan = people.resolve(people.login("rowan"))
    ana = people.resolve(people.login("ana"))
    assert rowan is not None and ana is not None
    people.ids = {"rowan": "local:" + "a" * 32}
    people.door = cast(InvitedDoor, Door())
    assert people.permanent_id(rowan) == "local:" + "a" * 32
    assert people.permanent_id(ana) == "invited:1"
    identify = signed(people)
    statement = identify(rowan)
    assert statement is not None and statement.subject == people.permanent_id(rowan)
    people.ids = {}
    assert people.permanent_id(rowan) is None and identify(rowan) is None
