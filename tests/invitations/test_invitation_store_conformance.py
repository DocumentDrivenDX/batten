"""One conformance suite, every invitation store: joining, uses, revocation and removal
(SD-034, 5.2, 5.5 and 5.7). Add a new provider to the `stores` fixture."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from batten.contracts import INVITED_PERSON, WORKSPACE_PERSON
from batten.invitations import (
    Created,
    InvitationError,
    Join,
    Joined,
    Person,
    Request,
    Store,
    plan,
)
from batten.invitations.memory import MemoryStore
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.identity import COMPONENT as IDENTITY
from batten.postgres.invitations import PostgresInvitations
from invitation_kit import (
    ANA,
    BEN,
    CAL,
    HOST,
    NOW,
    ORGANIZER,
    OTHER_ROOM,
    ROOM,
    RULES,
    for_ana,
    shared,
)
from pgsupport import SCHEMA

Stores = Callable[[str], Store]


@pytest.fixture(
    params=["memory", pytest.param("postgres", marks=pytest.mark.integration)]
)
async def stores(request: pytest.FixtureRequest) -> AsyncIterator[Stores]:
    """Makes stores that share nothing, one per application name."""
    if request.param == "memory":
        yield lambda _: MemoryStore()
        return
    database = request.getfixturevalue("store_database")
    source = ConnectionSource(SourceSettings(database, SCHEMA, max_size=8))
    await source.prepare([IDENTITY])
    yield lambda application: PostgresInvitations(source, application)
    await source.aclose()


@pytest.fixture
def store(stores: Stores) -> Store:
    return stores("test.app")


async def created(store: Store, request: Request) -> Created:
    made = plan(RULES, HOST, ORGANIZER, request, NOW)
    await store.add(made.invitation)
    return made


def joining(
    made: Created,
    person: Person,
    *,
    later: timedelta = timedelta(minutes=1),
    fields: dict[str, str] | None = None,
    on_roster: bool = False,
    token: str | None = None,
) -> Join:
    given = {"title": "Reviewer"} if fields is None else fields
    if made.invitation.fields == ():
        given = {} if fields is None else fields
    return Join(token or made.token, person, NOW + later, given, on_roster)


async def person_of(store: Store, person: Person) -> str:
    return (await store.admissions(person.user_id))[0].person_id


async def refused(awaited: Awaitable[Any]) -> str:
    with pytest.raises(InvitationError) as error:
        await awaited
    return error.value.code


async def test_the_invited_address_joins_with_the_role_and_scope_only(
    store: Store,
) -> None:
    made = await created(store, for_ana())
    joined = await store.join(joining(made, replace(ANA, email="ANA@example.test")))
    admission = joined.admission
    assert joined.new
    assert (admission.subject, admission.user_id) == (ANA.subject, ANA.user_id)
    assert (admission.role, admission.scope) == ("guest", ROOM)
    assert admission.invitation_id == made.invitation.id
    assert dict(admission.fields) == {"title": "Reviewer"}
    assert await store.admissions(ANA.user_id) == (admission,)


async def test_the_same_person_opening_the_link_again_is_already_in(
    store: Store,
) -> None:
    made = await created(store, for_ana())
    first = await store.join(joining(made, ANA))
    again = await store.join(joining(made, ANA, later=timedelta(days=9)))
    assert again == Joined(first.admission, new=False)
    assert len(await store.admissions(ANA.user_id)) == 1


async def test_a_second_person_on_a_single_use_invitation_is_refused(
    store: Store,
) -> None:
    made = await created(store, shared(uses=1))
    await store.join(joining(made, BEN))
    assert await refused(store.join(joining(made, CAL))) == "invitation_used"
    assert await store.admissions(CAL.user_id) == ()


async def test_an_address_invitation_admits_no_other_address(store: Store) -> None:
    made = await created(store, for_ana())
    assert await refused(store.join(joining(made, BEN))) == "email_mismatch"


async def test_a_shared_link_admits_each_person_until_its_limit(store: Store) -> None:
    made = await created(store, shared(uses=2))
    assert (await store.join(joining(made, ANA))).new
    assert (await store.join(joining(made, BEN))).new
    assert await refused(store.join(joining(made, CAL))) == "invitation_used"
    assert (await store.join(joining(made, ANA))).new is False


async def test_concurrent_joins_never_take_the_last_use_twice(store: Store) -> None:
    made = await created(store, shared(uses=1))
    people = [
        Person(f"user:p{n}@example.test", str(3000 + n), f"p{n}@example.test")
        for n in range(8)
    ]
    results = await asyncio.gather(
        *(store.join(joining(made, p)) for p in people), return_exceptions=True
    )
    admitted = [r for r in results if isinstance(r, Joined)]
    assert len(admitted) == 1
    assert all(
        isinstance(r, InvitationError) and r.code == "invitation_used"
        for r in results
        if not isinstance(r, Joined)
    )


async def test_a_wrong_secret_looks_like_no_invitation(store: Store) -> None:
    made = await created(store, for_ana())
    id = made.invitation.id
    wrong = f"{id}.{'A' * 43}"
    unknown = f"{'0' * 32}.{made.token.split('.')[1]}"
    assert (
        await refused(store.join(joining(made, ANA, token=wrong)))
        == "invitation_unknown"
    )
    assert (
        await refused(store.join(joining(made, ANA, token=unknown)))
        == "invitation_unknown"
    )
    assert (
        await refused(store.join(joining(made, ANA, token="nonsense")))
        == "invitation_unknown"
    )


async def test_an_expired_invitation_admits_nobody_new(store: Store) -> None:
    made = await created(store, for_ana())
    late = joining(made, ANA, later=timedelta(days=7))
    assert await refused(store.join(late)) == "invitation_expired"


async def test_a_revoked_invitation_admits_nobody_new_and_keeps_who_joined(
    store: Store,
) -> None:
    made = await created(store, shared(uses=3))
    first = await store.join(joining(made, ANA))
    revoked = await store.revoke(made.invitation.id, NOW + timedelta(hours=1))
    again = await store.revoke(made.invitation.id, NOW + timedelta(hours=2))
    assert revoked.revoked_at == again.revoked_at == NOW + timedelta(hours=1)
    assert (
        await refused(store.join(joining(made, BEN, later=timedelta(hours=2))))
        == "invitation_revoked"
    )
    assert (
        await store.join(joining(made, ANA, later=timedelta(hours=2)))
    ).admission == first.admission
    assert await refused(store.revoke("0" * 32, NOW)) == "invitation_unknown"


async def test_a_person_on_the_roster_is_not_admitted_by_invitation(
    store: Store,
) -> None:
    made = await created(store, for_ana())
    assert await refused(store.join(joining(made, ANA, on_roster=True))) == "on_roster"


async def test_another_user_id_on_an_admitted_subject_is_refused(store: Store) -> None:
    first = await created(store, shared(uses=3))
    await store.join(joining(first, ANA))
    reused = replace(ANA, user_id="9999")
    assert await refused(store.join(joining(first, reused))) == "mismatch"
    second = await created(store, for_ana())
    assert await refused(store.join(joining(second, reused))) == "mismatch"


async def test_the_declared_fields_are_required_exactly(store: Store) -> None:
    made = await created(store, for_ana())
    for fields in (
        {},
        {"title": ""},
        {"title": "x", "extra": "y"},
        {"title": "a\nb"},
        {"title": "x" * 513},
    ):
        assert (
            await refused(store.join(joining(made, ANA, fields=fields)))
            == "fields_invalid"
        )
    assert (await store.join(joining(made, ANA, fields={"title": "x" * 512}))).new


async def test_removal_acts_on_the_scope_and_a_removed_person_cannot_rejoin_by_the_same_link(
    store: Store,
) -> None:
    made = await created(store, shared(uses=5))
    other = await created(
        store, Request("member", OTHER_ROOM, timedelta(days=7), uses=5)
    )
    await store.join(joining(made, ANA))
    await store.join(joining(other, ANA))
    removed = await store.remove(
        await person_of(store, ANA), ROOM, NOW + timedelta(hours=1)
    )
    assert removed == 1
    assert (
        await store.remove(await person_of(store, ANA), ROOM, NOW + timedelta(hours=2))
        == 0
    )
    held = {a.scope: a.removed_at for a in await store.admissions(ANA.user_id)}
    assert held == {ROOM: NOW + timedelta(hours=1), OTHER_ROOM: None}
    assert (
        await refused(store.join(joining(made, ANA, later=timedelta(hours=3))))
        == "removed"
    )


async def test_a_new_invitation_admits_a_removed_person_again(store: Store) -> None:
    made = await created(store, for_ana())
    await store.join(joining(made, ANA))
    await store.remove(await person_of(store, ANA), ROOM, NOW + timedelta(hours=1))
    again = await created(store, for_ana())
    joined = await store.join(joining(again, ANA, later=timedelta(hours=2)))
    assert joined.new and joined.admission.removed_at is None
    live = [a for a in await store.admissions(ANA.user_id) if a.removed_at is None]
    assert [a.invitation_id for a in live] == [again.invitation.id]


async def test_an_invitation_id_is_kept_once(store: Store) -> None:
    made = await created(store, for_ana())
    assert await refused(store.add(made.invitation)) == "duplicate"
    assert await store.get(made.invitation.id) == made.invitation
    assert await store.get("0" * 32) is None


async def test_invitations_are_listed_by_scope_oldest_first(store: Store) -> None:
    first = await created(store, for_ana())
    later = plan(RULES, HOST, ORGANIZER, shared(), NOW + timedelta(minutes=5))
    await store.add(later.invitation)
    elsewhere = plan(RULES, HOST, ORGANIZER, for_ana(scope=OTHER_ROOM), NOW)
    await store.add(elsewhere.invitation)
    listed = await store.listed(ROOM)
    assert [i.id for i in listed] == [first.invitation.id, later.invitation.id]


async def test_a_person_keeps_one_minted_id_across_invitations(store: Store) -> None:
    first = await store.join(joining(await created(store, for_ana()), ANA))
    second = await store.join(
        joining(
            await created(store, for_ana(scope=OTHER_ROOM)),
            ANA,
            later=timedelta(hours=1),
        )
    )
    ben = await store.join(joining(await created(store, shared()), BEN))
    person = first.admission.person_id
    assert person.startswith(INVITED_PERSON)
    assert len(person) == len(INVITED_PERSON) + 32
    assert second.admission.person_id == person
    assert ben.admission.person_id not in {person, BEN.user_id, BEN.email}
    assert ANA.email not in person and ANA.user_id not in person


async def test_the_person_id_has_its_own_prefix_and_is_not_made_from_the_address(
    stores: Stores,
) -> None:
    assert (INVITED_PERSON, WORKSPACE_PERSON) == ("invited:", "workspace-user:")
    ids = []
    for application in ("first.app", "second.app"):
        store = stores(application)
        joined = await store.join(joining(await created(store, for_ana()), ANA))
        ids.append(joined.admission.person_id)
    for person in ids:
        assert re.fullmatch(r"invited:[0-9a-f]{32}", person)
        assert not person.startswith(("user:", WORKSPACE_PERSON, "account-user:"))
    assert len(set(ids)) == len(ids)


async def test_the_person_id_follows_the_user_id_under_a_new_address(
    store: Store,
) -> None:
    first = await store.join(joining(await created(store, shared()), ANA))
    moved = Person("user:ana.new@example.test", ANA.user_id, "ana.new@example.test")
    again = await store.join(
        joining(await created(store, for_ana(email=moved.email)), moved)
    )
    assert again.new
    assert again.admission.person_id == first.admission.person_id
    assert again.admission.subject == moved.subject
    assert len(await store.admissions(ANA.user_id)) == 2


async def test_a_new_holder_of_a_removed_persons_address_is_refused(
    store: Store,
) -> None:
    made = await created(store, shared(uses=5))
    await store.join(joining(made, ANA))
    await store.remove(await person_of(store, ANA), ROOM, NOW + timedelta(hours=1))
    successor = replace(ANA, user_id="9999")
    later = timedelta(hours=2)
    assert (
        await refused(store.join(joining(made, successor, later=later))) == "mismatch"
    )
    fresh = await created(store, for_ana())
    assert (
        await refused(store.join(joining(fresh, successor, later=later))) == "mismatch"
    )
    assert await store.admissions(successor.user_id) == ()


async def test_a_removed_admission_does_not_free_a_use(store: Store) -> None:
    made = await created(store, shared(uses=1))
    await store.join(joining(made, ANA))
    await store.remove(await person_of(store, ANA), ROOM, NOW + timedelta(hours=1))
    later = timedelta(hours=2)
    assert (
        await refused(store.join(joining(made, BEN, later=later))) == "invitation_used"
    )


async def test_one_person_joining_two_invitations_at_once_gets_one_id(
    store: Store,
) -> None:
    for n in range(10):
        person = Person(f"user:p{n}@example.test", str(5000 + n), f"p{n}@example.test")
        first = await created(store, for_ana(email=person.email))
        second = await created(store, for_ana(email=person.email, scope=OTHER_ROOM))
        a, b = await asyncio.gather(
            store.join(joining(first, person)), store.join(joining(second, person))
        )
        assert a.new and b.new
        assert a.admission.person_id == b.admission.person_id
        held = await store.admissions(person.user_id)
        assert {h.scope for h in held} == {ROOM, OTHER_ROOM}
        assert len({h.person_id for h in held}) == 1


async def test_a_join_whose_record_fails_keeps_nothing(store: Store) -> None:
    made = await created(store, shared(uses=1))
    seen: list[Joined] = []

    async def broken(joined: Joined) -> None:
        seen.append(joined)
        raise OSError("record unavailable")

    with pytest.raises(OSError, match="record unavailable"):
        await store.join(replace(joining(made, ANA), recorded=broken))
    assert [j.new for j in seen] == [True]
    assert await store.admissions(ANA.user_id) == ()

    async def kept(joined: Joined) -> None:
        seen.append(joined)

    first = await store.join(replace(joining(made, BEN), recorded=kept))
    again = await store.join(replace(joining(made, BEN), recorded=kept))
    assert seen[1:] == [first, again] and not again.new
    assert await refused(store.join(replace(joining(made, CAL), recorded=kept))) == (
        "invitation_used"
    )
    assert len(seen) == 3
