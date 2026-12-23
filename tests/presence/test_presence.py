"""CONTRACT-037 conformance 3 to 5: verification and enrollment with a software authenticator."""

from __future__ import annotations

from typing import cast

import pytest
from authenticator import SoftAuthenticator
from batten.contracts import Actor, OperationCall
from batten.presence import (
    PresenceRefused,
    challenge_binding,
    credential_ref,
    inputs_digest,
)
from presence_kit import APPLICATION, ORIGIN, OTHER, PERSON, RP, enroll, presence_kit
from webauthn.helpers import base64url_to_bytes

INPUTS: dict[str, object] = {"candidate": "c-1", "digest": "ab" * 32}


def call(
    presence: dict[str, object] | None,
    *,
    operation: str = "approve",
    inputs: dict[str, object] | None = None,
    actor: Actor = PERSON,
) -> OperationCall:
    return OperationCall(
        operation, INPUTS if inputs is None else inputs, actor, presence=presence
    )


async def test_an_assertion_for_the_exact_call_is_admitted_once() -> None:
    presence, store, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    options = await presence.challenge(PERSON, "approve", INPUTS)
    signed = authenticator.get(options)
    assert await presence.verify(call(signed)) is None
    assert await presence.verify(call(signed)) == "presence_invalid"
    (stored,) = await store.credentials(PERSON.subject)
    assert stored.sign_count == 1 and stored.last_used_at is not None


async def test_the_challenge_names_the_operation_and_the_digest() -> None:
    presence, _, records, _ = presence_kit()
    await enroll(presence, records)
    options = await presence.challenge(PERSON, "approve", INPUTS)
    challenge = base64url_to_bytes(str(options["challenge"]))
    digest = inputs_digest("approve", INPUTS)
    assert len(challenge) == 64
    assert challenge[32:] == challenge_binding(
        APPLICATION, PERSON.subject, "approve", digest
    )
    assert options["userVerification"] == "required"


OTHER_CALLS = {
    "another operation": lambda signed: call(signed, operation="attest"),
    "other inputs": lambda signed: call(
        signed, inputs={"candidate": "c-2", "digest": "ab" * 32}
    ),
    "another person": lambda signed: call(signed, actor=OTHER),
}


@pytest.mark.parametrize("case", sorted(OTHER_CALLS))
async def test_an_assertion_for_another_call_is_refused(case: str) -> None:
    presence, _, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    signed = authenticator.get(await presence.challenge(PERSON, "approve", INPUTS))
    assert await presence.verify(OTHER_CALLS[case](signed)) == "presence_invalid"


async def test_another_persons_authenticator_is_refused() -> None:
    presence, _, records, _ = presence_kit()
    await enroll(presence, records)
    theirs = await enroll(presence, records, OTHER)
    options = await presence.challenge(PERSON, "approve", INPUTS)
    assert await presence.verify(call(theirs.get(options))) == "presence_invalid"


async def test_an_expired_challenge_is_refused() -> None:
    presence, _, records, clock = presence_kit()
    authenticator = await enroll(presence, records)
    options = await presence.challenge(PERSON, "approve", INPUTS)
    clock.advance(121)
    assert await presence.verify(call(authenticator.get(options))) == (
        "presence_invalid"
    )


async def test_a_wrong_origin_or_relying_party_is_refused() -> None:
    presence, _, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    options = await presence.challenge(PERSON, "approve", INPUTS)
    phished = authenticator.get(options, origin="https://elsewhere.example.test")
    assert await presence.verify(call(phished)) == "presence_invalid"
    options = await presence.challenge(PERSON, "approve", INPUTS)
    other_rp = authenticator.get(options, rp_id="elsewhere.example.test")
    assert await presence.verify(call(other_rp)) == "presence_invalid"


async def test_an_assertion_without_user_verification_is_refused() -> None:
    presence, _, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    authenticator.verifies = False
    options = await presence.challenge(PERSON, "approve", INPUTS)
    assert await presence.verify(call(authenticator.get(options))) == (
        "presence_invalid"
    )


async def test_a_counter_that_goes_back_marks_the_credential_suspect() -> None:
    presence, store, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    for _ in range(2):
        options = await presence.challenge(PERSON, "approve", INPUTS)
        assert await presence.verify(call(authenticator.get(options))) is None
    options = await presence.challenge(PERSON, "approve", INPUTS)
    cloned = authenticator.get(options, count=1)
    assert await presence.verify(call(cloned)) == "presence_invalid"
    suspect = await store.credential(authenticator.id)
    assert suspect is not None and suspect.suspect
    assert await store.credentials(PERSON.subject) == ()


async def test_an_unsigned_low_counter_does_not_mark_the_credential() -> None:
    presence, store, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    options = await presence.challenge(PERSON, "approve", INPUTS)
    assert await presence.verify(call(authenticator.get(options))) is None
    options = await presence.challenge(PERSON, "approve", INPUTS)
    forged = authenticator.get(options, count=0)
    response = cast(dict[str, object], forged["response"])
    response["signature"] = "AAAA"
    assert await presence.verify(call({**forged, "response": response})) == (
        "presence_invalid"
    )
    kept = await store.credential(authenticator.id)
    assert kept is not None and not kept.suspect


async def test_a_removed_credential_is_refused_at_once() -> None:
    presence, store, records, clock = presence_kit()
    authenticator = await enroll(presence, records)
    options = await presence.challenge(PERSON, "approve", INPUTS)
    await store.remove(authenticator.id, clock())
    assert await presence.verify(call(authenticator.get(options))) == (
        "presence_invalid"
    )


async def test_malformed_assertions_are_refused() -> None:
    presence, _, records, _ = presence_kit()
    await enroll(presence, records)
    assert await presence.verify(call({})) == "presence_invalid"
    assert await presence.verify(call({"id": "x", "response": {}})) == (
        "presence_invalid"
    )


async def test_a_non_person_never_gets_a_challenge() -> None:
    presence, _, records, _ = presence_kit()
    await enroll(presence, records)
    for actor in (
        Actor(PERSON.subject, "job", "batch"),
        Actor(PERSON.subject, PERSON.session, delegation="agent"),
    ):
        with pytest.raises(PresenceRefused):
            await presence.challenge(actor, "approve", INPUTS)


async def test_enrollment_is_audited_and_announced() -> None:
    presence, store, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    reference = credential_ref(authenticator.id)
    assert records.notices == [("enrolled", PERSON.subject, reference)]
    assert ("succeeded", None) in records.coded("presence:enroll")
    assert records.details[-1][3] == {"presence_credential": reference}
    assert (PERSON.subject, "presence:step_up", "succeeded") in records.frames
    assert (PERSON.subject, "presence:enroll", "succeeded") in records.frames
    (stored,) = await store.credentials(PERSON.subject)
    assert stored.transports == ("internal",)


async def test_enrollment_without_a_valid_grant_stores_nothing() -> None:
    presence, store, records, clock = presence_kit()
    authenticator = SoftAuthenticator(RP.id, ORIGIN)
    with pytest.raises(PresenceRefused):
        await presence.registration_options(
            PERSON, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        )
    ticket = await presence.start_step_up(PERSON)
    with pytest.raises(PresenceRefused):
        await presence.finish_step_up(PERSON, ticket, "guessed")
    ticket = await presence.start_step_up(OTHER)
    their_grant = await presence.finish_step_up(
        OTHER, ticket, records.code(OTHER.subject)
    )
    with pytest.raises(PresenceRefused):
        await presence.registration_options(PERSON, their_grant)
    ticket = await presence.start_step_up(PERSON)
    grant = await presence.finish_step_up(PERSON, ticket, records.code(PERSON.subject))
    options = await presence.registration_options(PERSON, grant)
    stolen_session = Actor(PERSON.subject, "another-session")
    with pytest.raises(PresenceRefused):
        await presence.register(stolen_session, grant, authenticator.create(options))
    with pytest.raises(PresenceRefused):
        await presence.register(PERSON, grant, authenticator.create(options))
    ticket = await presence.start_step_up(PERSON)
    grant = await presence.finish_step_up(PERSON, ticket, records.code(PERSON.subject))
    options = await presence.registration_options(PERSON, grant)
    await presence.register(PERSON, grant, authenticator.create(options))
    with pytest.raises(PresenceRefused):
        await presence.register(
            PERSON, grant, SoftAuthenticator(RP.id, ORIGIN).create(options)
        )
    ticket = await presence.start_step_up(PERSON)
    late = await presence.finish_step_up(PERSON, ticket, records.code(PERSON.subject))
    clock.advance(301)
    with pytest.raises(PresenceRefused):
        await presence.registration_options(PERSON, late)
    assert len(await store.credentials(PERSON.subject)) == 1
    assert await store.credentials(OTHER.subject) == ()
    assert (PERSON.subject, "presence:enroll", "denied") in records.frames


async def test_enrollment_needs_user_verification_and_the_right_origin() -> None:
    presence, store, records, _ = presence_kit()
    for authenticator, origin in (
        (SoftAuthenticator(RP.id, ORIGIN, verifies=False), None),
        (SoftAuthenticator(RP.id, ORIGIN), "https://elsewhere.example.test"),
    ):
        ticket = await presence.start_step_up(PERSON)
        grant = await presence.finish_step_up(
            PERSON, ticket, records.code(PERSON.subject)
        )
        options = await presence.registration_options(PERSON, grant)
        with pytest.raises(Exception):
            await presence.register(
                PERSON, grant, authenticator.create(options, origin=origin)
            )
    assert await store.credentials(PERSON.subject) == ()


async def test_a_step_up_code_allows_five_attempts() -> None:
    presence, _, records, _ = presence_kit()
    ticket = await presence.start_step_up(PERSON)
    for _ in range(5):
        with pytest.raises(PresenceRefused):
            await presence.finish_step_up(PERSON, ticket, "wrong")
    with pytest.raises(PresenceRefused):
        await presence.finish_step_up(PERSON, ticket, records.code(PERSON.subject))
