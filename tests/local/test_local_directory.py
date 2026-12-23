"""The identity directory on the local host (CONTRACT-036), in a neutral admin view.

`tests/directory` runs the conformance suite over the same directories. Here an application
asks, through a hook and the whole host."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from batten.asgi import AppListing, LocalIdentities
from batten.capabilities import Context, Proceed
from batten.contracts import (
    ArtifactRef,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.directory import DirectoryError
from batten.hosting.local import LocalApplication, LocalRuntime, LocalSettings
from batten.hosting.local._app_cli import _hooked_host
from batten.hosting.local._bundle_capabilities import BundleCapabilities, bindings
from batten.hosting.local._directory import actors_directory
from batten.hosting.local._observations import LocalObservations
from batten.runtime import Host
from test_desk_entitlements import Desk, definition

DECLARED = {"directory": {"read": ["self", "people", "groups", "members"]}}
ARTIFACT = ArtifactRef("admin", "digest")
FIND = Operation("find", False)


async def find(
    call: OperationCall, context: Context, proceed: Proceed
) -> OperationOutcome:
    """An admin view's search: whom, and which groups, an access record can name."""
    directory = context.directory()
    text = str(call.inputs["text"])
    try:
        people = await directory.find_user_identities(text)
        groups = await directory.find_groups(text)
    except DirectoryError as error:
        return OperationOutcome("denied", call.key or "", {}, error.code)
    found = {
        "people": [[p.subject, p.display_name, p.active] for p in people.items],
        "groups": [g.id for g in groups.items],
    }
    return OperationOutcome("succeeded", call.key or "", found)


class Nothing:
    async def prepare(self) -> None: ...

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        raise AssertionError("the hook answers")

    async def aclose(self) -> None: ...


def person(name: str, **more: object) -> dict[str, object]:
    return {"profile": {"name": name}, "operations": ["find"], **more}


PEOPLE = {
    "ana": person("Ana Lead", directory="all"),
    "ben": person("Ben Lead"),
    "worker": person("Leader of jobs"),
}


def settings(data: Path) -> LocalSettings:
    return LocalSettings(data, 8832, 4, 60.0, 65536, 16, 600.0)


def admin(data: Path) -> LocalRuntime:
    """Its directory needs no database, so this host is never opened."""
    return LocalRuntime(
        LocalApplication(
            AppListing("admin", "Admin", "Fabricated admin view", "admin.svg"),
            ARTIFACT,
            data / "model.json",
            data,
            (FIND,),
            PEOPLE,
            {subject: f"admin_{subject}" for subject in PEOPLE},
            {"leads": ["ana", "ben", "worker"], "misleading": []},
            {},
            lambda _tables, _subjects: Nothing(),
            capability_settings=DECLARED,
            hooks={"find": find},
            job_subject="worker",
        ),
        settings(data),
    )


def asking(host: Host, identities: LocalIdentities) -> Callable[..., Any]:
    async def ask(who: str, text: str) -> tuple[str | None, object]:
        actor = identities.resolve(identities.login(who))
        assert actor is not None
        found = await host.invoke_scoped(OperationCall("find", {"text": text}, actor))
        return found.code, found.result

    return ask


async def test_an_admin_view_runs_without_a_workspace(tmp_path: Path) -> None:
    local = admin(tmp_path)
    ask = asking(local.host, local.identities)
    async with local.host:
        assert await local.host.admit(ARTIFACT)
        both = [["ana", "Ana Lead", True], ["ben", "Ben Lead", True]]
        everyone = {"people": both, "groups": ["leads", "misleading"]}
        assert await ask("ana", "lead") == (None, everyone)
        assert await ask("ben", "lead") == ("permission_denied", {})
        local.identities.revoke("ben")
        assert (await ask("ana", "ben"))[1]["people"] == [["ben", "Ben Lead", False]]


async def test_a_prepared_release_answers_from_its_fixture_actors(
    tmp_path: Path,
) -> None:
    actors = {
        "ana": {"name": "Ana Lead", "groups": ["leads"], "directory": "all"},
        "ben": {"name": "Ben Lead"},
    }
    identities = LocalIdentities(PEOPLE, max_sessions=4, ttl_seconds=60.0)
    observations = LocalObservations(tmp_path, ARTIFACT.id, timeout_ms=5_000)
    host = _hooked_host(
        ARTIFACT,
        (FIND,),
        identities,
        observations,
        Nothing(),
        BundleCapabilities({}, DECLARED),
        {"find": find},
        replace(
            bindings([], None), directory=actors_directory(actors, identities.revoked)
        ),
    )
    ask = asking(host, identities)
    try:
        async with host:
            assert await host.admit(ARTIFACT)
            both = [["ana", "Ana Lead", True], ["ben", "Ben Lead", True]]
            assert await ask("ana", "lead") == (
                None,
                {"people": both, "groups": ["leads"]},
            )
            assert await ask("ben", "lead") == ("permission_denied", {})
    finally:
        await observations.aclose()


@pytest.mark.parametrize("view", ["everything", "", None, ["all"]])
def test_an_unknown_view_refuses_the_start(view: object) -> None:
    with pytest.raises(ValueError, match="self or all"):
        actors_directory({"ana": {"name": "Ana", "directory": view}}, ())


@asynccontextmanager
async def desk(data: Path) -> AsyncGenerator[Desk]:
    """The approval desk with the admin view, where Alex manages access."""
    given = definition(ran := [])
    alex: Any = given.people["alex"]
    manager = {**alex, "operations": [*alex["operations"], "find"], "directory": "all"}
    local = LocalRuntime(
        replace(
            given,
            people={**given.people, "alex": manager},
            operations=(*given.operations, FIND),
            capability_settings=DECLARED,
            hooks={"find": find},
        ),
        settings(data),
    )
    try:
        await local.initialize()
        await local.open()
        await local.host.start()
        assert await local.host.admit(local.application.artifact)
        yield Desk(local, ran)
    finally:
        await local.aclose()


@pytest.mark.integration
async def test_an_access_record_from_a_found_person_and_group_decides(
    tmp_path: Path,
) -> None:
    async with desk(tmp_path / "data") as app:
        ask = asking(app.local.host, app.local.identities)
        found = (await ask("alex", "review"))[1]["groups"]
        person = (await ask("alex", "blake"))[1]["people"]
        assert found == ["reviewers"]
        for kind, subject in (("group", found[0]), ("person", person[0][0])):
            with app.batch() as db:
                db.execute("DELETE FROM approval_app.entitlements")
            request = await app.submitted("casey")
            assert await app.decide("blake", request) == "not_entitled"
            app.grant(kind, subject, "*", "allow", None)
            assert await app.decide("blake", request) is None
