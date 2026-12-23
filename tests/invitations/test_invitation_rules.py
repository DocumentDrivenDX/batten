"""Who may invite whom, and the shape of what is created (SD-034, 5.1 and 5.3)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from batten.invitations import (
    InvitationError,
    Request,
    RoleRule,
    Rules,
    Scope,
    hash_secret,
    parse_token,
    plan,
)
from invitation_kit import HOST, NOW, ORGANIZER, ROOM, RULES, for_ana, shared


def refused(request: Request, roles: frozenset[str] = ORGANIZER) -> str:
    with pytest.raises(InvitationError) as error:
        plan(RULES, HOST, roles, request, NOW)
    return error.value.code


def test_a_single_use_invitation_keeps_only_the_hash_of_its_secret() -> None:
    created = plan(RULES, HOST, ORGANIZER, for_ana(), NOW)
    invitation = created.invitation
    id, secret = parse_token(created.token)
    assert id == invitation.id
    assert invitation.secret_hash == hash_secret(secret)
    assert secret not in repr(invitation)
    assert invitation.email == "ana@example.test"
    assert (invitation.limit, invitation.multiple) == (1, False)
    assert invitation.expires_at == NOW + timedelta(days=7)
    assert invitation.fields == ("title",)
    assert invitation.inviter == HOST


def test_two_invitations_never_share_an_id_or_a_secret() -> None:
    tokens = {plan(RULES, HOST, ORGANIZER, for_ana(), NOW).token for _ in range(50)}
    assert len(tokens) == 50
    assert len({t.split(".")[0] for t in tokens}) == 50


def test_a_shared_link_has_no_address_and_a_use_limit() -> None:
    invitation = plan(RULES, HOST, ORGANIZER, shared(uses=5), NOW).invitation
    assert (invitation.email, invitation.limit, invitation.multiple) == (None, 5, True)


@pytest.mark.parametrize(
    ("request_", "roles", "code"),
    [
        (for_ana(role="owner"), ORGANIZER, "not_invitable"),
        (for_ana(), frozenset({"guest"}), "not_inviter"),
        (for_ana(), frozenset(), "not_inviter"),
        (for_ana(scope=Scope("project", "p-1")), ORGANIZER, "scope_not_allowed"),
        (for_ana(scope=Scope("room", "")), ORGANIZER, "scope_not_allowed"),
        (for_ana(lifetime=timedelta(days=31)), ORGANIZER, "lifetime_not_allowed"),
        (for_ana(lifetime=timedelta(0)), ORGANIZER, "lifetime_not_allowed"),
        (for_ana(email=None), ORGANIZER, "not_shareable"),
        (for_ana(uses=2), ORGANIZER, "uses_not_allowed"),
        (for_ana(email="no-at-sign"), ORGANIZER, "malformed"),
        (for_ana(email="ana@"), ORGANIZER, "malformed"),
        (for_ana(email="ana@example.test\n"), ORGANIZER, "malformed"),
        (shared(uses=0), ORGANIZER, "uses_not_allowed"),
        (shared(uses=51), ORGANIZER, "uses_not_allowed"),
    ],
)
def test_what_the_release_and_the_operator_do_not_allow_is_refused(
    request_: Request, roles: frozenset[str], code: str
) -> None:
    assert refused(request_, roles) == code


@pytest.mark.parametrize(
    "token",
    ["", "x.y", "0" * 32, "0" * 32 + "." + "a" * 42, "G" * 32 + "." + "a" * 43],
)
def test_a_malformed_token_is_an_unknown_invitation(token: str) -> None:
    with pytest.raises(InvitationError) as error:
        parse_token(token)
    assert error.value.code == "invitation_unknown"


@pytest.mark.parametrize(
    "rules",
    [
        lambda: Rules({}, timedelta(0), 1),
        lambda: Rules({}, timedelta(days=1), 0),
        lambda: Rules(
            {"r": RoleRule(frozenset(), frozenset({"room"}))}, timedelta(days=1), 1
        ),
        lambda: Rules(
            {"r": RoleRule(frozenset({"a"}), frozenset())}, timedelta(days=1), 1
        ),
        lambda: Rules(
            {"r": RoleRule(frozenset({"a"}), frozenset({"room"}), fields=("x", "x"))},
            timedelta(days=1),
            1,
        ),
        lambda: Rules(
            {"r": RoleRule(frozenset({"a"}), frozenset({"room"}), fields=("Bad",))},
            timedelta(days=1),
            1,
        ),
    ],
)
def test_rules_that_could_admit_by_omission_are_refused(rules) -> None:
    with pytest.raises(ValueError):
        rules()


def test_times_must_be_timezone_aware() -> None:
    with pytest.raises(ValueError):
        plan(RULES, HOST, ORGANIZER, for_ana(), NOW.replace(tzinfo=None))


def test_the_scope_is_kept_as_given() -> None:
    assert plan(RULES, HOST, ORGANIZER, for_ana(), NOW).invitation.scope == ROOM
