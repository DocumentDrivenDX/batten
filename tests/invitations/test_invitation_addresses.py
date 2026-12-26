"""How an invitation's address is compared (SD-039, 3.6)."""

from __future__ import annotations

import pytest
from batten.invitations import InvitationError, Join, Person, decide, parse_token, plan
from invitation_kit import HOST, NOW, ORGANIZER, RULES, for_ana


def admitted(invited: str, joining: str) -> bool:
    created = plan(RULES, HOST, ORGANIZER, for_ana(email=invited), NOW)
    _, secret = parse_token(created.token)
    person = Person(f"user:{joining}", "9001", joining)
    try:
        decide(
            Join(token=created.token, person=person, at=NOW, fields={"title": "t"}),
            created.invitation,
            secret,
            (),
            0,
        )
    except InvitationError as error:
        assert error.code == "email_mismatch"
        return False
    return True


@pytest.mark.parametrize(
    ("invited", "joining"),
    [
        ("Ana@Example.TEST", "ana@example.test"),
        ("ana@example.test", "ANA@EXAMPLE.TEST"),
        ("caf\u00e9@example.test", "caf\u00e9@example.test"),
        ("\u00c9a@example.test", "\u00c9a@example.test"),
        ("ana@b\u00fccher.test", "ana@b\u00fccher.test"),
    ],
)
def test_addresses_that_are_the_same_match(invited: str, joining: str) -> None:
    assert admitted(invited, joining)


@pytest.mark.parametrize(
    ("invited", "joining"),
    [
        ("kim@example.test", "\u212aim@example.test"),
        ("\u212aim@example.test", "kim@example.test"),
        ("ana@kiwi.test", "ana@\u212aiwi.test"),
        ("ana@mail.test", "ana@ma\u0130l.test"),
        ("ana@mail.test", "ana@ma\u0131l.test"),
        ("\u00c9a@example.test", "\u00e9a@example.test"),
        ("ana.b@example.test", "anab@example.test"),
        ("ana@example.test", "ana+x@example.test"),
        ("ana@b\u00fccher.test", "ana@xn--bcher-kva.test"),
        ("ana@xn--bcher-kva.test", "ana@b\u00fccher.test"),
        ("caf\u00e9@example.test", "cafe\u0301@example.test"),
    ],
)
def test_addresses_that_differ_do_not_match(invited: str, joining: str) -> None:
    assert not admitted(invited, joining)


@pytest.mark.parametrize(
    "address",
    ["an\x00a@example.test", "ana@example.test\n", "a" * 242 + "@example.test"],
)
def test_an_address_with_a_control_character_or_over_254_characters_is_no_address(
    address: str,
) -> None:
    assert len(address) > 254 or not address.isprintable()
    assert not admitted("ana@example.test", address)
    with pytest.raises(InvitationError) as error:
        plan(RULES, HOST, ORGANIZER, for_ana(email=address), NOW)
    assert error.value.code == "malformed"


def test_an_address_of_254_characters_is_still_an_address() -> None:
    address = "a" * 241 + "@example.test"
    assert len(address) == 254
    assert admitted(address, address.upper())


def test_the_address_is_stored_as_given_and_folded_at_comparison() -> None:
    created = plan(RULES, HOST, ORGANIZER, for_ana(email="Ana@Example.TEST"), NOW)
    assert created.invitation.email == "Ana@Example.TEST"
