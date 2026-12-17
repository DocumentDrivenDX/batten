"""What is declared, what a host binds, the time limit, and the fixture provider's own rules."""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from batten.capabilities import HostCapabilities, permission_drafts
from batten.directory import (
    DirectoryError,
    GroupIdentity,
    IdentityDirectory,
    UserIdentity,
    parse_directory,
)
from batten.directory._values import KINDS
from batten.directory.memory import FixturePerson, MemoryIdentityDirectory
from directory_kit import Capture, Gate, memory
from directory_people import ADA, GROUPS, PEOPLE, SAM, actor

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "settings",
    [
        None,
        [],
        {},
        {"read": []},
        {"read": "self"},
        {"read": ["self", "self"]},
        {"read": ["everything"]},
        {"read": [["self"]]},
        {"read": ["self"], "write": ["people"]},
    ],
)
def test_a_wrong_declaration_is_refused(settings: object) -> None:
    with pytest.raises(DirectoryError, match="invalid_request"):
        parse_directory(settings)
    with pytest.raises(DirectoryError, match="invalid_request"):
        permission_drafts({"directory": settings})


def test_the_schema_names_the_same_kinds() -> None:
    path = ROOT / "docs/helix/02-design/schemas/identity-directory.schema.json"
    schema = json.loads(path.read_text())
    assert schema["properties"]["read"]["items"]["enum"] == list(KINDS)


def test_a_host_without_a_directory_refuses_an_application_that_declares_one() -> None:
    with pytest.raises(DirectoryError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), {"directory": {"read": ["self"]}})


async def test_a_late_directory_is_unavailable() -> None:
    """Even when its answer, which comes too late, is a good one."""
    kit = memory()
    directory = MemoryIdentityDirectory(PEOPLE, GROUPS)
    assert inspect.signature(IdentityDirectory).parameters["deadline"].default == 5.0

    class Allowed:
        async def check(self, operation: str) -> None: ...
        async def observe(
            self, operation: str, outcome: str, mutation: bool
        ) -> None: ...

    async def late() -> Any:
        await asyncio.sleep(0.5)
        return await directory.groups(actor(ADA), 0, 10)

    kit.backend.instead = late
    client = IdentityDirectory(
        frozenset(KINDS), kit.backend, actor(ADA), None, Allowed(), deadline=0.01
    )
    with pytest.raises(DirectoryError, match="unavailable"):
        await client.list_groups()


async def test_an_answer_about_somebody_else_is_unavailable() -> None:
    kit = memory()

    async def another() -> UserIdentity:
        return SAM.identity

    kit.backend.instead = another
    directory = kit.invocation(actor(ADA)).directory()
    assert await directory.get_user_by_id(SAM.identity.id) == SAM.identity
    with pytest.raises(DirectoryError, match="unavailable"):
        await directory.get_user_by_id(ADA.identity.id)


async def test_a_call_gives_back_the_entries_it_did_not_use() -> None:
    """Of the 500, three short pages use 15. A failed page and an absent person use none."""
    kit = memory()
    context = kit.invocation(actor(ADA))

    async def fail() -> Any:
        raise RuntimeError("down")

    for _ in range(3):
        assert len((await context.directory().list_groups(limit=100)).items) == 5
    assert await context.directory().get_user_by_id("nobody") is None
    kit.backend.instead = fail
    with pytest.raises(DirectoryError, match="unavailable"):
        await context.directory().list_user_identities(limit=100)
    kit.backend.instead = None
    sizes = [
        len((await context.directory().list_user_identities(limit=100)).items)
        for _ in range(5)
    ]
    assert sizes == [100, 100, 100, 100, 85]


async def test_the_fixture_orders_by_name_and_refuses_the_rest() -> None:
    directory = MemoryIdentityDirectory(PEOPLE, GROUPS)
    page = await directory.groups(actor(ADA), 0, 10)
    assert [g.display_name for g in page.items] == sorted(
        str(g.display_name) for g in GROUPS
    )
    for call in (
        directory.users(actor(SAM), 0, 10),
        directory.groups(actor(SAM), 0, 10),
        directory.users(actor(SAM), 0, 10, group_id=SAM.groups[0]),
        directory.user(actor(SAM), "nobody"),
    ):
        with pytest.raises(DirectoryError, match="permission_denied"):
            await call


def test_a_person_the_fixture_does_not_know_has_no_id() -> None:
    directory = MemoryIdentityDirectory([SAM], GROUPS)
    assert directory.own_id(actor(ADA)) is None
    assert directory.own_id(actor(SAM)) == SAM.identity.id


TWICE = FixturePerson(UserIdentity("other", SAM.identity.subject))


@pytest.mark.parametrize(
    ("people", "groups"),
    [
        ([SAM, SAM], GROUPS),
        ([SAM, TWICE], GROUPS),
        ([], [GroupIdentity("g"), GroupIdentity("g")]),
        ([FixturePerson(UserIdentity("1"), ("absent",))], GROUPS),
        ([FixturePerson(UserIdentity("1"), view="everything")], GROUPS),
    ],
)
def test_an_inconsistent_fixture_is_refused(people: Any, groups: Any) -> None:
    with pytest.raises(ValueError, match="fixture"):
        MemoryIdentityDirectory(people, groups)
