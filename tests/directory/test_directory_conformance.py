"""One conformance suite, every identity directory: what CONTRACT-036 promises either way.

It goes through the client, as a hook does, so the checks, the bounds and the audit are covered
as well as the provider."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from batten.capabilities import PermissionBindingConfig, permission_drafts
from batten.contracts import Actor
from batten.directory import DirectoryError, Found, IdentityDirectory, UserIdentity
from batten.permissions import LOCAL_POLICY, Ledger, default_allow
from batten.permissions._local import LOCAL_APPROVER
from batten.permissions.sqlite import SqliteEventStore
from directory_kit import ALL, Kit, memory
from directory_people import ADA, BARE, GROUPS, KIM, NAMED, SAM, TWIN, actor

Call = Callable[[IdentityDirectory], Awaitable[Any]]
SAM_ID, ADA_ID = SAM.identity.id, ADA.identity.id
CALLS: dict[str, tuple[str, str, Call]] = {
    "current": (
        "self",
        "get_current_user_identity",
        lambda d: d.get_current_user_identity(),
    ),
    "everyone": ("people", "list_user_identities", lambda d: d.list_user_identities()),
    "members": (
        "members",
        "list_user_identities",
        lambda d: d.list_user_identities(group_id="g-200"),
    ),
    "find people": (
        "people",
        "find_user_identities",
        lambda d: d.find_user_identities("plain"),
    ),
    "by id": ("people", "get_user_by_id", lambda d: d.get_user_by_id(KIM.identity.id)),
    "every group": ("groups", "list_groups", lambda d: d.list_groups()),
    "find groups": ("groups", "find_groups", lambda d: d.find_groups("review")),
    "groups of another": (
        "members",
        "get_groups_by_user_id",
        lambda d: d.get_groups_by_user_id(KIM.identity.id),
    ),
}
each_call = pytest.mark.parametrize(
    ("kind", "method", "call"), CALLS.values(), ids=list(CALLS)
)


@pytest.fixture(params=[memory], ids=["memory"])
def kit(request: pytest.FixtureRequest) -> Kit:
    """A provider built from the shared fixture. Add a new provider's factory to the list."""
    built: Kit = request.param()
    return built


def ids(page: Any) -> list[str]:
    return [item.id for item in page.items]


async def refused(awaited: Awaitable[Any]) -> str:
    with pytest.raises(DirectoryError) as error:
        await awaited
    return error.value.code


async def through(kit: Kit, ask: Callable[[IdentityDirectory, str | None], Any]):
    """Every page of a listing, each read in an invocation of its own."""
    found: list[str] = []
    cursor = None
    while True:
        page = await ask(kit.invocation(actor(ADA)).directory(), cursor)
        found += ids(page)
        cursor = page.next_cursor
        if cursor is None:
            return found, page.truncated


# The eight calls


async def test_each_call_answers_from_the_fixture(kit: Kit) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    assert await directory.get_current_user_identity() == ADA.identity
    assert await directory.get_user_by_id(KIM.identity.id) == KIM.identity
    assert await directory.get_user_by_id("nobody") is None
    assert (await directory.find_user_identities("plain")).items == (SAM.identity,)
    assert set((await directory.list_groups()).items) == set(GROUPS)
    assert set(ids(await directory.find_groups("review"))) == {"g-200", "g-400"}
    assert len((await directory.list_user_identities()).items) == 50


async def test_a_persons_groups_and_a_groups_members_agree(kit: Kit) -> None:
    for group in ("g-100", "g-200", "g-300", "g-400"):
        directory = kit.invocation(actor(ADA)).directory()
        members = set(ids(await directory.list_user_identities(group_id=group)))
        assert members == {p.identity.id for p in NAMED if group in p.groups}
        for one in NAMED:
            found = await directory.get_groups_by_user_id(one.identity.id)
            assert (group in ids(found)) is (one.identity.id in members)


async def test_what_the_directory_did_not_report_is_none(kit: Kit) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    found = await directory.get_user_by_id(BARE.identity.id)
    assert found == UserIdentity(BARE.identity.id, None, None, None, None)


async def test_a_person_and_a_group_with_one_id_stay_apart(kit: Kit) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    assert await directory.get_user_by_id("g-300") == TWIN.identity
    assert ids(await directory.get_groups_by_user_id("g-300")) == ["g-200"]
    members = await directory.list_user_identities(group_id="g-300")
    assert set(ids(members)) == {ADA_ID, SAM_ID}


async def test_a_result_names_what_the_host_matches_access_records_on(kit: Kit) -> None:
    for one in (ADA, SAM):
        caller = actor(one)
        directory = kit.invocation(caller).directory()
        found = await directory.get_current_user_identity()
        assert found.subject == caller.subject
        assert found.id == kit.own_id(caller)
        groups = await directory.get_groups_by_user_id(found.id)
        assert set(ids(groups)) == kit.reported_groups(caller)


# Paging


async def test_pages_hold_every_entry_once(kit: Kit) -> None:
    found, truncated = await through(
        kit, lambda d, c: d.list_user_identities(group_id="g-200", limit=1, cursor=c)
    )
    assert sorted(found) == sorted(p.identity.id for p in (SAM, KIM, TWIN, BARE))
    assert not truncated
    groups, _ = await through(kit, lambda d, c: d.list_groups(limit=2, cursor=c))
    assert sorted(groups) == [g.id for g in GROUPS]


async def test_a_listing_stops_at_a_thousand_and_says_so(kit: Kit) -> None:
    found, truncated = await through(
        kit, lambda d, c: d.list_user_identities(limit=70, cursor=c)
    )
    assert len(found) == len(set(found)) == 1000
    assert truncated


@pytest.mark.parametrize("limit", [0, 101, -1, True, 5.0, "5", None])
async def test_a_limit_outside_the_bounds_is_refused(kit: Kit, limit: Any) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    assert await refused(directory.list_groups(limit=limit)) == "invalid_request"
    assert kit.backend.asked == 0


async def test_the_eleventh_call_of_an_invocation_is_refused(kit: Kit) -> None:
    context = kit.invocation(actor(ADA))
    for _ in range(10):
        await context.directory().get_current_user_identity()
    again = context.directory()
    assert await refused(again.get_current_user_identity()) == "limit_reached"
    assert kit.backend.asked == 10
    assert kit.capture.frames[-1][2] == "limit_reached"
    await kit.invocation(actor(ADA)).directory().get_current_user_identity()


async def test_a_page_is_cut_to_what_the_invocation_may_still_read(kit: Kit) -> None:
    context = kit.invocation(actor(ADA))
    cursor = None
    for size in (100, 100, 100, 100, 80):
        page = await context.directory().list_user_identities(limit=size, cursor=cursor)
        cursor = page.next_cursor
    cut = await context.directory().list_user_identities(limit=50, cursor=cursor)
    assert len(cut.items) == 20 and cut.next_cursor is not None and not cut.truncated
    more = context.directory().list_groups(limit=1)
    assert await refused(more) == "limit_reached"
    later = kit.invocation(actor(ADA)).directory()
    page = await later.list_user_identities(limit=10, cursor=cut.next_cursor)
    assert len(page.items) == 10 and not set(page.items) & set(cut.items)


async def test_calls_made_at_once_cannot_pass_the_ceiling_together(kit: Kit) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    pages = await asyncio.gather(
        *(directory.list_user_identities(limit=100) for _ in range(8)),
        return_exceptions=True,
    )
    read = [page for page in pages if not isinstance(page, BaseException)]
    assert sum(len(page.items) for page in read) == 500
    late = [page for page in pages if isinstance(page, DirectoryError)]
    assert [error.code for error in late] == ["limit_reached"] * 3


async def test_a_cursor_works_only_for_its_own_listing(kit: Kit) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    page = await directory.list_user_identities(group_id="g-200", limit=1)
    cursor = page.next_cursor
    assert cursor is not None and len(cursor) <= 512
    wrong = [
        directory.list_user_identities(cursor=cursor),
        directory.list_user_identities(group_id="g-300", cursor=cursor),
        directory.find_user_identities("g-200", cursor=cursor),
        directory.get_groups_by_user_id("g-200", cursor=cursor),
    ]
    for call in wrong:
        assert await refused(call) == "invalid_request"
    assert kit.backend.asked == 1


@pytest.mark.parametrize(
    "cursor", ["", "x", "é", "e30=", "W10=", 5, b"W10=", "A" * 513]
)
async def test_a_malformed_cursor_is_refused(kit: Kit, cursor: Any) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    assert await refused(directory.list_groups(cursor=cursor)) == "invalid_request"
    assert kit.backend.asked == 0


# Find


async def test_find_ignores_case_and_reads_names_and_logins(kit: Kit) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    for text in ("SAM PLAIN", "  plain ", "sam@EXAMPLE"):
        assert ids(await directory.find_user_identities(text)) == [SAM_ID]
    assert ids(await directory.find_groups("ADMIN")) == ["g-100"]
    assert (await directory.find_groups("g-100")).items == ()


@pytest.mark.parametrize(
    "text", ["", "a", " a ", "a" * 65, 'sa"m', "sa\\m", "sa\nm", "sa\0m", None, 12]
)
async def test_text_outside_the_bounds_is_refused(kit: Kit, text: Any) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    assert await refused(directory.find_user_identities(text)) == "invalid_request"
    assert await refused(directory.find_groups(text)) == "invalid_request"
    assert kit.backend.asked == 0


@pytest.mark.parametrize("text", ["s*m", "%%", "userName co sam", "' or 1 eq 1"])
async def test_filter_syntax_is_plain_text(kit: Kit, text: str) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    assert (await directory.find_user_identities(text)).items == ()


# A person without rights


async def test_a_person_without_rights_sees_themselves(kit: Kit) -> None:
    directory = kit.invocation(actor(SAM)).directory()
    assert await directory.get_current_user_identity() == SAM.identity
    own = await directory.get_groups_by_user_id(SAM_ID)
    assert set(ids(own)) == set(SAM.groups)


async def test_a_person_without_rights_sees_nobody_else(kit: Kit) -> None:
    """A refusal, or only what they may see when a directory filters without saying so."""
    mine = {SAM_ID, *SAM.groups}
    for name, (_, _, call) in CALLS.items():
        if name == "current":
            continue
        try:
            answer = await call(kit.invocation(actor(SAM)).directory())
        except DirectoryError as error:
            assert error.code == "permission_denied"
        else:
            assert answer is None or set(ids(answer)) <= mine


async def test_absent_and_hidden_people_read_the_same(kit: Kit) -> None:
    told = []
    for id in (ADA_ID, "nobody"):
        try:
            told.append(await kit.invocation(actor(SAM)).directory().get_user_by_id(id))
        except DirectoryError as error:
            told.append(error.code)
    assert told[0] == told[1]


async def test_one_persons_answer_never_reaches_another(kit: Kit) -> None:
    async def who(of: Any) -> UserIdentity:
        directory = kit.invocation(actor(of)).directory()
        return await directory.get_current_user_identity()

    asked = [ADA, SAM] * 10
    assert await asyncio.gather(*map(who, asked)) == [p.identity for p in asked]


async def test_a_cursor_carries_no_rights(kit: Kit) -> None:
    page = await kit.invocation(actor(ADA)).directory().list_user_identities(limit=1)
    directory = kit.invocation(actor(SAM)).directory()
    try:
        answer = await directory.list_user_identities(cursor=page.next_cursor)
    except DirectoryError as error:
        assert error.code == "permission_denied"
    else:
        assert set(ids(answer)) <= {SAM_ID}


# Grants and refusals


@each_call
async def test_each_call_needs_its_one_grant(
    kit: Kit, kind: str, method: str, call: Call
) -> None:
    others = tuple(k for k in ALL if k != kind)
    directory = kit.invocation(actor(ADA), others).directory()
    assert await refused(call(directory)) == "not_declared"
    assert kit.backend.asked == 0
    await call(kit.invocation(actor(ADA), (kind,)).directory())
    assert kit.capture.frames[-1][1] == f"directory:read:{kind}:{method}"


async def test_a_persons_own_groups_need_only_self(kit: Kit) -> None:
    directory = kit.invocation(actor(ADA), ("self",)).directory()
    assert set(ids(await directory.get_groups_by_user_id(ADA_ID))) == set(ADA.groups)
    assert await refused(directory.get_groups_by_user_id(SAM_ID)) == "not_declared"
    kit.own_id = lambda _: None  # a host that does not know the person's own id
    unknown = kit.invocation(actor(ADA), ("self",)).directory()
    assert await refused(unknown.get_groups_by_user_id(ADA_ID)) == "not_declared"


async def test_a_revoked_grant_stops_the_next_call(kit: Kit, tmp_path: Path) -> None:
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), LOCAL_POLICY, lambda: datetime.now(UTC)
    )
    drafts = permission_drafts({"directory": {"read": list(ALL)}})
    assert {d.key for d in drafts} == {f"directory/read/{kind}" for kind in ALL}
    assert {d.risk for d in drafts} == {"data"}
    grants = await default_allow(ledger, "admin", "r1", "a" * 64, drafts)
    binding = PermissionBindingConfig(ledger, "admin", "r1", grants)
    directory = kit.invocation(actor(ADA), ALL, binding).directory()
    await directory.list_groups()
    (asked,) = (i.request for i in grants.items if i.key == "directory/read/groups")
    granted = ledger._state.granted[asked]
    await ledger.revoke(granted, "no longer needed", LOCAL_APPROVER)
    assert await refused(directory.list_groups()) == "permission_denied"
    assert await directory.get_current_user_identity() == ADA.identity
    assert kit.backend.asked == 2


@each_call
@pytest.mark.parametrize("who", ["batch", "service"])
async def test_a_job_has_no_person(
    kit: Kit, kind: str, method: str, call: Call, who: Literal["batch", "service"]
) -> None:
    job = Actor(actor(ADA).subject, kind=who)  # even with a person's own subject
    assert await refused(call(kit.invocation(job).directory())) == "no_person"
    assert kit.backend.asked == 0
    assert kit.capture.frames == [(job, f"directory:read:{kind}:{method}", "no_person")]


async def test_an_ended_scope_is_refused(kit: Kit) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    kit.gate.live = False
    assert await refused(directory.list_groups()) == "permission_denied"
    assert kit.backend.asked == 0


@pytest.mark.parametrize("id", ["", "x" * 257, "a\nb", None, 7])
async def test_a_bad_id_is_refused(kit: Kit, id: Any) -> None:
    directory = kit.invocation(actor(ADA)).directory()
    assert await refused(directory.get_user_by_id(id)) == "invalid_request"
    assert await refused(directory.get_groups_by_user_id(id)) == "invalid_request"
    if id is not None:
        members = directory.list_user_identities(group_id=id)
        assert await refused(members) == "invalid_request"
    assert kit.backend.asked == 0


@each_call
async def test_a_refusal_by_the_directory_is_not_an_empty_answer(
    kit: Kit, kind: str, method: str, call: Call
) -> None:
    async def deny() -> Any:
        raise DirectoryError("permission_denied", "Ada")

    kit.backend.instead = deny
    directory = kit.invocation(actor(ADA)).directory()
    with pytest.raises(DirectoryError) as error:
        await call(directory)
    assert error.value.code == "permission_denied"
    assert "Ada" not in error.value.detail


@each_call
async def test_a_directory_that_fails_is_unavailable(
    kit: Kit, kind: str, method: str, call: Call
) -> None:
    async def fail() -> Any:
        raise RuntimeError("secret detail")

    async def odd() -> Any:
        raise DirectoryError("limit_reached")

    for instead in (fail, odd):
        kit.backend.instead = instead
        directory = kit.invocation(actor(ADA)).directory()
        assert await refused(call(directory)) == "unavailable"
        assert kit.capture.frames[-1][2] == "unavailable"


WRONG: dict[str, Any] = {
    "nothing": None,
    "a list": [],
    "another type": Found(("Ada",)),
    "an empty id": Found((UserIdentity(""),)),
    "too many": Found(tuple(UserIdentity(str(n)) for n in range(101))),
    "no progress": Found((), 0),
    "too far": Found((), 101),
    "a person with a bad field": UserIdentity("1", active=cast(Any, "yes")),
}


@pytest.mark.parametrize("answer", WRONG.values(), ids=list(WRONG))
async def test_an_answer_out_of_shape_is_unavailable(kit: Kit, answer: Any) -> None:
    async def wrong() -> Any:
        return answer

    kit.backend.instead = wrong
    directory = kit.invocation(actor(ADA)).directory()
    everyone = directory.list_user_identities(limit=100)
    assert await refused(everyone) == "unavailable"
    assert await refused(directory.list_groups(limit=100)) == "unavailable"
    assert await refused(directory.get_current_user_identity()) == "unavailable"


# Audit


@each_call
async def test_each_call_records_the_person_the_method_and_the_count(
    kit: Kit, kind: str, method: str, call: Call
) -> None:
    caller = actor(ADA)
    answer = await call(kit.invocation(caller).directory())
    count = len(answer.items) if hasattr(answer, "items") else 1
    name = f"directory:read:{kind}:{method}"
    assert kit.capture.frames == [
        (caller, name, "started"),
        (caller, name, f"ok items={count} truncated=false"),
    ]


async def test_the_audit_names_nobody_but_the_person_asking(kit: Kit) -> None:
    for of in (ADA, SAM):
        for _, _, call in CALLS.values():
            try:
                await call(kit.invocation(actor(of)).directory())
            except DirectoryError:
                continue
    text = " ".join(f"{name} {status}" for _, name, status in kit.capture.frames)
    for one in NAMED:
        who = one.identity
        known = (who.subject, who.login, who.display_name, who.id)
        assert not any(value in text for value in known if value)
    assert not any(value in text for value in ("plain", "review", "g-200", "Admins"))


@each_call
@pytest.mark.parametrize(("lost", "asked"), [("started", 0), ("ok", 1)])
async def test_without_audit_there_is_no_result(
    kit: Kit, kind: str, method: str, call: Call, lost: str, asked: int
) -> None:
    kit.capture.fail = lost
    directory = kit.invocation(actor(ADA)).directory()
    assert await refused(call(directory)) == "audit_unavailable"
    assert kit.backend.asked == asked
