"""`decide`: typed subjects, the parent chain, exclusions, expiry and failure."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest
from batten.contracts import Actor, Operation, OperationOutcome, Resource
from batten.entitlements import (
    Decision,
    EntitlementRow,
    Entitlements,
    parse_entitlements,
)
from batten.entitlements._values import check_operations
from entitled import ADA, OPERATIONS, SETTINGS, Application, row

ITEM, A = ("item", "one"), ("workspace", "A")


async def decide(
    app: Application, kind: str = "item", id: str = "one", actor: Actor = ADA
) -> Decision:
    async with app.host() as host:
        assert host.entitlements is not None
        return await host.entitlements.decide(actor, "change", kind, id)


async def test_an_invited_person_is_decided_under_their_permanent_id() -> None:
    """SD-034 5.4: rows for the sign-in subject no longer count, and an unknown id refuses."""
    held = "invited:" + "1" * 32
    app = Application(row(held, "item", "one"))
    app.invited["ada"] = held
    assert (await decide(app)).reason == "allowed"
    app.rows = [row("ada", "item", "one")]
    assert (await decide(app)).reason == "not_entitled"
    app.unknown.add("ada")
    assert (await decide(app)).reason == "entitlement_unavailable"


@pytest.mark.parametrize(
    "subject", ["ada", "fabricated:ada", "user:ada@example.org", "invited:1", "local:"]
)
async def test_a_person_row_that_is_no_permanent_id_refuses_the_resource(
    subject: str,
) -> None:
    """The row cannot be matched to anybody, so a deny written that way must not fail open."""
    bad = EntitlementRow("person", subject, "change", "item", "one", "deny")
    app = Application(row("ada", "item", "one"), bad)
    assert (await decide(app)).reason == "entitlement_unavailable"


async def test_a_group_row_is_not_held_to_the_form_of_an_id() -> None:
    app = Application(row("not an id", "item", "one", group=True))
    app.groups["ada"] = {"not an id"}
    assert (await decide(app)).reason == "allowed"


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ([], "not_entitled"),
        ([row("ada", "item", "one")], "allowed"),
        ([row("ada", "item", "*")], "allowed"),
        ([row("ada", "item", "one", action="*")], "allowed"),
        ([row("ada", "item", "one", action="read")], "not_entitled"),
        ([row("ada", "item", "two")], "not_entitled"),
        ([row("bo", "item", "one")], "not_entitled"),
        ([row("ada", "workspace", "A")], "allowed"),  # a container's row reaches down
        ([row("ada", "workspace", "B")], "not_entitled"),
        ([row("ada", "workspace", "one")], "not_entitled"),  # the kind must match too
        ([row("ada", "item", "one"), row("ada", "item", "one", "deny")], "excluded"),
        ([row("ada", "item", "one", "deny"), row("ada", "item", "one")], "excluded"),
        ([row("ada", "item", "one"), row("ada", "workspace", "A", "deny")], "excluded"),
        ([row("ada", "workspace", "A"), row("ada", "item", "one", "deny")], "excluded"),
        ([row("ada", "item", "one"), row("ada", "item", "two", "deny")], "allowed"),
        ([row("staff", "item", "*", group=True)], "allowed"),
        (
            [row("ada", "item", "one"), row("staff", "item", "*", "deny", group=True)],
            "excluded",
        ),
        ([row("other", "item", "*", group=True)], "not_entitled"),
    ],
)
async def test_the_rows_decide(rows: list[EntitlementRow], reason: str) -> None:
    app = Application()
    app.rows = rows
    app.groups["ada"] = {"staff"}
    assert await decide(app) == Decision(reason == "allowed", reason, (ITEM, A))


async def test_a_subject_is_typed() -> None:
    """Conformance 8: a person named like a group does not get the group's rows, and a
    group named like a person does not get the person's."""
    app = Application(row("staff", "item", "*", group=True))
    person = Actor("staff", "session-2")
    assert (await decide(app, actor=person)).reason == "not_entitled"
    app = Application(row("staff", "item", "*"))
    app.groups["ada"] = {"staff"}
    assert (await decide(app)).reason == "not_entitled"


async def test_an_expired_row_is_ignored() -> None:
    now = datetime.now(UTC)
    past, future = now - timedelta(seconds=1), now + timedelta(hours=1)
    assert not (
        await decide(Application(row("ada", "item", "one", expires_at=past)))
    ).allowed
    app = Application(
        row("ada", "item", "one", expires_at=future),
        row("ada", "item", "one", "deny", expires_at=past),
    )
    assert (await decide(app)).allowed


async def test_the_parent_comes_from_the_record_read_as_the_caller() -> None:
    app = Application(row("ada", "workspace", "A"))
    assert (await decide(app)).allowed
    assert app.resolved == [("ada", "one")]
    app.parents["one"] = "B"
    assert await decide(app) == Decision(
        False, "not_entitled", (ITEM, ("workspace", "B"))
    )


async def test_an_unreadable_record_reads_like_an_absent_one() -> None:
    app = Application(row("ada", "item", "*"))
    app.hidden.add(("ada", "one"))
    hidden, absent = await decide(app), await decide(app, id="none")
    assert hidden == absent == Decision(False, "not_entitled")


async def test_an_unreadable_parent_refuses_unless_it_is_the_top() -> None:
    """What is above an unreadable folder may exclude the person. Nothing is above a
    workspace, so it is not read."""
    settings = {
        "kinds": [
            {"id": "workspace", "resolve": "locate"},
            {"id": "folder", "parent": "workspace", "resolve": "locate"},
            {"id": "item", "parent": "folder", "resolve": "locate"},
        ],
        "actions": ["change"],
    }
    app = Application(row("ada", "item", "*"))
    app.parents |= {"one": "F", "F": "A", "A": None}
    entitlements = Entitlements(
        app.source(settings), {o.id: o for o in OPERATIONS}, app.invoke
    )
    app.hidden = {("ada", "A")}
    assert (await entitlements.decide(ADA, "change", "item", "one")).allowed
    assert app.resolved == [("ada", "one"), ("ada", "F")]
    app.hidden = {("ada", "F")}
    assert await entitlements.decide(ADA, "change", "item", "one") == Decision(
        False, "not_entitled"
    )


async def test_an_id_the_record_does_not_spell_that_way_is_refused() -> None:
    """Otherwise ` one ` would miss the exclusion on `one` and match the allow on `*`."""
    app = Application(row("ada", "item", "*"), row("ada", "item", "one", "deny"))
    app.answer = OperationOutcome("succeeded", "", {"id": "one", "parent_id": "A"})
    assert (await decide(app, id=" one ")).reason == "not_entitled"


async def test_a_record_may_say_it_has_no_parent() -> None:
    app = Application(row("ada", "item", "loose"))
    assert await decide(app, id="loose") == Decision(
        True, "allowed", (("item", "loose"),)
    )


async def test_a_container_is_decided_without_reading_it() -> None:
    app = Application(row("ada", "workspace", "A"))
    assert await decide(app, "workspace", "A") == Decision(True, "allowed", (A,))
    assert app.resolved == []


@pytest.mark.parametrize(
    "answer",
    [
        OperationOutcome("unavailable", "", {}, "provider_unavailable"),
        OperationOutcome("succeeded", "", {"id": "one"}),  # it does not name its parent
        OperationOutcome("succeeded", "", {"parent_id": "A"}),
        OperationOutcome("succeeded", "", {"id": "one", "parent_id": 7}),
    ],
)
async def test_a_failed_resolve_refuses(answer: OperationOutcome) -> None:
    app = Application(row("ada", "item", "*"))
    app.answer = answer
    assert await decide(app) == Decision(False, "entitlement_unavailable")


async def test_failed_rows_and_unknown_groups_refuse() -> None:
    app = Application(row("ada", "item", "*"))
    app.rows_error = OSError("down")
    refused = Decision(False, "entitlement_unavailable", (ITEM, A))
    assert await decide(app) == refused
    app.rows_error = None
    app.groups["ada"] = None  # a group's exclusion could not be seen
    assert await decide(app) == refused


@pytest.mark.parametrize(
    "bad",
    [
        row("ada", "itme", "one", "deny"),
        row("ada", "item", "one", "deny", action="chnage"),
        row("ada", "item", "one", "dney"),
    ],
)
async def test_a_row_with_an_undeclared_value_refuses(bad: EntitlementRow) -> None:
    """It may be an exclusion with a misspelled name."""
    app = Application(row("ada", "item", "one"))
    app.rows.append(bad)
    assert (await decide(app)).reason == "entitlement_unavailable"


async def test_undeclared_names_and_other_actors() -> None:
    app = Application(row("ada", "item", "*"))
    assert (await decide(app, "nothing")).reason == "not_entitled"
    service = Actor("ada", "session-1", "service")
    assert (await decide(app, actor=service)).reason == "not_entitled"
    app.resolved.clear()
    batch = Actor("job", "session-1", "batch")
    assert await decide(app, actor=batch) == Decision(True, "allowed")
    assert app.resolved == []


def kinds(*items: Mapping[str, object], **more: object) -> dict[str, object]:
    return {"kinds": list(items), "actions": ["read"], **more}


CHAIN = [{"id": "k0"}] + [
    {"id": f"k{n}", "parent": f"k{n - 1}", "resolve": "locate"} for n in range(1, 5)
]


@pytest.mark.parametrize(
    "settings",
    [
        None,
        {},
        kinds(),
        kinds({"id": "Item"}),
        kinds({"id": "item"}, {"id": "item"}),
        kinds({"id": "item", "parent": "workspace", "resolve": "locate"}),
        kinds({"id": "a"}, {"id": "item", "parent": "a"}),  # nothing reads the parent
        kinds({"id": "item", "parent": "item", "resolve": "locate"}),
        kinds({"id": "item", "extra": 1}),
        kinds(*CHAIN),
        kinds({"id": "item"}, extra=1),
        kinds({"id": "item"}, grants="Not A Name"),
        kinds({"id": "item"}, held_action="change"),
        {"kinds": [{"id": "item"}], "actions": []},
        {"kinds": [{"id": "item"}], "actions": ["*"]},
    ],
)
def test_an_unsound_declaration_is_refused(settings: object) -> None:
    with pytest.raises(ValueError, match="invalid_declaration"):
        parse_entitlements(settings)


def test_the_defaults_and_the_deepest_chain() -> None:
    found = parse_entitlements(kinds(*CHAIN[:4]))
    assert (found.grants, found.held_action) == ("entitlements", "read")
    assert found.resolves == {"locate"}


@pytest.mark.parametrize(
    "changed",
    [
        (Operation("other", False),),  # no such resolve
        (Operation("locate", True),),
        (Operation("locate", False, resource=Resource("item", "id", "read")),),
        (*OPERATIONS, Operation("x", True, resource=Resource("thing", "id", "read"))),
        (*OPERATIONS, Operation("x", True, resource=Resource("item", "id", "drop"))),
        (  # a record whose readability nothing checks
            *OPERATIONS,
            Operation("x", True, resource=Resource("workspace", "id", "read")),
        ),
    ],
)
def test_operations_that_do_not_match_are_refused(
    changed: tuple[Operation, ...],
) -> None:
    settings = parse_entitlements(SETTINGS)
    check_operations(settings, {op.id: op for op in OPERATIONS})
    with pytest.raises(ValueError, match="invalid_declaration"):
        check_operations(settings, {op.id: op for op in changed})
