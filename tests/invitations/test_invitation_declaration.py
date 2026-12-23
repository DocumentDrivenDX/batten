"""What a release may declare about invitations, and what the operator may allow."""

from datetime import timedelta
from typing import Any

import pytest
from batten.contracts import Operation, Resource
from batten.invitations import (
    Allowance,
    RoleRule,
    check_release,
    parse_allowance,
    parse_declaration,
    rules,
)

DECLARED = {
    "invitable": {
        "guest": {"inviters": ["organizer"], "scopes": ["room"]},
        "member": {"inviters": ["organizer"], "scopes": ["room"], "sharedLink": True},
    },
    "joinFields": {"guest": ["title", "company"]},
    "joined": "grant_invited",
}
OPERATIONS = {
    "grant_invited": Operation("grant_invited", True),
    "read_room": Operation("read_room", False),
    "edit_room": Operation("edit_room", True, resource=Resource("room", "id", "edit")),
    "approve": Operation("approve", True, person_only=True),
}
ROLES = {"guest", "member", "organizer"}


def test_a_declaration_gives_each_role_its_rule_and_names_the_joined_operation():
    found = parse_declaration(DECLARED)
    assert found.joined == "grant_invited"
    assert found.roles == {
        "guest": RoleRule(
            frozenset({"organizer"}), frozenset({"room"}), False, ("company", "title")
        ),
        "member": RoleRule(frozenset({"organizer"}), frozenset({"room"}), True, ()),
    }


def change(**given: object) -> dict[str, object]:
    return {**DECLARED, **given}


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {"invitable": DECLARED["invitable"]},
        {"joined": "grant_invited"},
        change(extra=1),
        change(invitable={}),
        change(invitable=[]),
        change(joined=""),
        change(joined=3),
        change(joinFields=[]),
        change(joinFields={"owner": ["title"]}),
        change(joinFields={"guest": ["Title"]}),
        change(joinFields={"guest": ["title", "title"]}),
        change(joinFields={"guest": []}),
        change(invitable={"guest": {"inviters": [], "scopes": ["room"]}}),
        change(invitable={"guest": {"inviters": ["organizer"], "scopes": []}}),
        change(invitable={"guest": {"inviters": ["organizer"]}}),
        change(invitable={"guest": {"inviters": "organizer", "scopes": ["room"]}}),
        change(invitable={"guest": {"inviters": ["a", "a"], "scopes": ["room"]}}),
        change(invitable={"guest": {"inviters": ["a b"], "scopes": ["room"]}}),
        change(
            invitable={
                "guest": {"inviters": ["a"], "scopes": ["room"], "sharedLink": "yes"}
            }
        ),
        change(invitable={"guest": {"inviters": ["a"], "scopes": ["room"], "x": 1}}),
        change(invitable={"": {"inviters": ["a"], "scopes": ["room"]}}),
    ],
)
def test_anything_else_is_an_invalid_declaration(bad: object):
    with pytest.raises(ValueError, match="invalid_declaration"):
        parse_declaration(bad)


def test_the_operator_allows_with_ceilings_or_turns_invitations_off():
    allowed = parse_allowance({"enabled": True, "maxLifetimeDays": 30, "maxUses": 200})
    assert allowed == Allowance(timedelta(days=30), 200)
    off = {"enabled": False, "maxLifetimeDays": 1, "maxUses": 1}
    assert parse_allowance(off) is None
    top = {"enabled": True, "maxLifetimeDays": 365, "maxUses": 10_000}
    assert parse_allowance(top) == Allowance(timedelta(days=365), 10_000)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {"enabled": True},
        {"enabled": True, "maxLifetimeDays": 30, "maxUses": 200, "x": 1},
        {"enabled": "yes", "maxLifetimeDays": 30, "maxUses": 200},
        {"enabled": True, "maxLifetimeDays": 0, "maxUses": 200},
        {"enabled": True, "maxLifetimeDays": 366, "maxUses": 200},
        {"enabled": True, "maxLifetimeDays": 30.0, "maxUses": 200},
        {"enabled": True, "maxLifetimeDays": True, "maxUses": 200},
        {"enabled": True, "maxLifetimeDays": 30, "maxUses": 0},
        {"enabled": True, "maxLifetimeDays": 30, "maxUses": 10_001},
        {"enabled": False, "maxLifetimeDays": 30, "maxUses": -1},
    ],
)
def test_an_allowance_out_of_shape_or_range_is_refused(bad: object):
    with pytest.raises(ValueError, match="access.invitations"):
        parse_allowance(bad)


def test_the_rules_join_the_declaration_and_the_ceilings():
    found = rules(parse_declaration(DECLARED), Allowance(timedelta(days=3), 9))
    assert (found.max_lifetime, found.max_uses) == (timedelta(days=3), 9)
    assert set(found.roles) == {"guest", "member"}


def check(declared=DECLARED, **given: Any) -> None:
    arguments: dict[str, Any] = {
        "roles": ROLES,
        "operations": OPERATIONS,
        "kinds": {"room"},
        "actions": {"read", "invite"},
        **given,
    }
    check_release(parse_declaration(declared), **arguments)


def test_a_release_that_matches_its_declaration_passes():
    check()


@pytest.mark.parametrize(
    ("declared", "given"),
    [
        (DECLARED, {"roles": {"guest", "member"}}),
        (DECLARED, {"roles": {"guest", "organizer"}}),
        (DECLARED, {"kinds": {"desk"}}),
        (DECLARED, {"actions": {"read"}}),
        (change(joined="missing"), {}),
        (change(joined="read_room"), {}),
        (change(joined="edit_room"), {}),
        (change(joined="approve"), {}),
    ],
)
def test_a_release_that_does_not_match_is_refused(declared, given):
    with pytest.raises(ValueError, match="invalid_declaration"):
        check(declared, **given)
