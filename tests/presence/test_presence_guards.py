"""CONTRACT-037: each guard of the verifier and of enrollment, alone, with its evidence."""

from __future__ import annotations

from datetime import datetime

import pytest
from authenticator import SoftAuthenticator
from batten.contracts import Actor, AuditFacts, OperationCall, audited
from batten.presence import (
    Pending,
    Presence,
    PresenceRefused,
    RelyingParty,
    credential_ref,
)
from batten.presence.memory import MemoryCredentialStore
from presence_kit import (
    ORIGIN,
    OTHER,
    PERSON,
    RP,
    Clock,
    Records,
    enroll,
    presence_kit,
)
from webauthn.helpers import base64url_to_bytes

INPUTS: dict[str, object] = {"candidate": "c-1"}
SESSIONLESS = Actor(PERSON.subject)
SAME_SESSION_OTHER = Actor(OTHER.subject, PERSON.session)


def call(presence: dict[str, object], actor: Actor = PERSON) -> OperationCall:
    return OperationCall("approve", INPUTS, actor, presence=presence)


Kit = tuple[Presence, MemoryCredentialStore, Records, Clock]


async def grant_for(actor: Actor = PERSON) -> tuple[Kit, str]:
    presence, store, records, clock = presence_kit()
    ticket = await presence.start_step_up(actor)
    grant = await presence.finish_step_up(actor, ticket, records.code(actor.subject))
    return (presence, store, records, clock), grant


@pytest.mark.parametrize(
    "actor",
    [SESSIONLESS, Actor(PERSON.subject, "job", "batch")],
    ids=["sessionless", "batch"],
)
async def test_the_verifier_itself_refuses_a_non_person(actor: Actor) -> None:
    presence, _, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    signed = authenticator.get(await presence.challenge(PERSON, "approve", INPUTS))
    assert await presence.verify(call(signed, actor)) == "person_only"


async def test_a_sessionless_person_gets_no_challenge_step_up_or_grant() -> None:
    presence, _, records, _ = presence_kit()
    await enroll(presence, records)
    ticket = await presence.start_step_up(PERSON)
    for step in (
        presence.challenge(SESSIONLESS, "approve", INPUTS),
        presence.start_step_up(SESSIONLESS),
        presence.finish_step_up(SESSIONLESS, ticket, records.code(PERSON.subject)),
    ):
        with pytest.raises(PresenceRefused, match="person_only"):
            await step
    assert records.coded("presence:step_up")[-1] == ("denied", "person_only")


async def test_a_challenge_from_one_session_is_refused_in_another() -> None:
    presence, _, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    signed = authenticator.get(await presence.challenge(PERSON, "approve", INPUTS))
    other_session = Actor(PERSON.subject, "second-session")
    assert await presence.verify(call(signed, other_session)) == "presence_invalid"


@pytest.mark.parametrize("extra", [{"crossOrigin": True}, {"topOrigin": ORIGIN}])
async def test_a_framed_assertion_is_refused(extra: dict[str, object]) -> None:
    presence, _, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    options = await presence.challenge(PERSON, "approve", INPUTS)
    assert await presence.verify(call(authenticator.get(options, extra=extra))) == (
        "cross_origin"
    )


async def test_a_framed_registration_is_refused() -> None:
    (presence, store, records, _), grant = await grant_for()
    options = await presence.registration_options(PERSON, grant)
    framed = SoftAuthenticator(RP.id, ORIGIN).create(
        options, extra={"crossOrigin": True}
    )
    with pytest.raises(PresenceRefused, match="cross_origin"):
        await presence.register(PERSON, grant, framed)
    assert records.coded("presence:enroll") == [("denied", "cross_origin")]


async def test_the_pending_bound_drops_the_oldest_challenge() -> None:
    presence, _, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    first = await presence.challenge(PERSON, "approve", INPUTS)
    for _ in range(8):
        last = await presence.challenge(PERSON, "approve", INPUTS)
    assert await presence.verify(call(authenticator.get(first))) == "presence_invalid"
    assert await presence.verify(call(authenticator.get(last))) is None


async def test_an_admitted_call_names_its_credential_in_the_audit_facts() -> None:
    presence, _, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    signed = authenticator.get(await presence.challenge(PERSON, "approve", INPUTS))
    facts = AuditFacts()
    with audited(facts):
        assert await presence.verify(call(signed)) is None
    assert facts.attributes["presence"] is True
    assert facts.attributes["presence_credential"] == credential_ref(authenticator.id)
    assert len(str(facts.attributes["presence_challenge"])) == 32
    assert len(str(facts.attributes["presence_digest"])) == 64


async def test_a_lost_counter_race_is_refused() -> None:
    presence, store, records, clock = presence_kit()
    authenticator = await enroll(presence, records)
    signed = authenticator.get(await presence.challenge(PERSON, "approve", INPUTS))
    assert not await store.used(authenticator.id, 7, 8, clock())
    taken = store.used

    async def raced(credential: bytes, expected: int, count: int, at: datetime) -> bool:
        await taken(credential, expected, count, clock())
        return False

    setattr(store, "used", raced)
    assert await presence.verify(call(signed)) == "presence_invalid"


async def test_a_suspect_credential_is_captured_and_announced() -> None:
    presence, _, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    options = await presence.challenge(PERSON, "approve", INPUTS)
    assert await presence.verify(call(authenticator.get(options))) is None
    options = await presence.challenge(PERSON, "approve", INPUTS)
    assert await presence.verify(call(authenticator.get(options, count=1))) == (
        "presence_invalid"
    )
    reference = credential_ref(authenticator.id)
    assert records.coded("presence:suspect") == [("denied", "counter_rollback")]
    assert records.notices[-1] == ("suspect", PERSON.subject, reference)


async def test_removal_is_captured_announced_and_refused_twice() -> None:
    presence, store, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    operator = Actor("operator", "operator-session", "service")
    assert await presence.remove(operator, authenticator.id)
    assert not await presence.remove(operator, authenticator.id)
    assert await store.credentials(PERSON.subject) == ()
    assert records.coded("presence:remove") == [("succeeded", None)]
    assert records.notices[-1] == (
        "removed",
        PERSON.subject,
        credential_ref(authenticator.id),
    )


async def test_a_failing_notice_is_captured_and_enrollment_stands() -> None:
    presence, store, records, _ = presence_kit()

    def broken(event: str, subject: str, credential: str) -> None:
        raise RuntimeError("mail relay down")

    setattr(presence, "_notice", broken)
    await enroll(presence, records)
    assert len(await store.credentials(PERSON.subject)) == 1
    assert records.coded("presence:notice") == [("denied", "notice_failed")]


async def test_a_store_outage_is_unavailable() -> None:
    presence, store, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    signed = authenticator.get(await presence.challenge(PERSON, "approve", INPUTS))

    async def down(kind: str, key: bytes) -> Pending | None:
        raise ConnectionError("store down")

    setattr(store, "take", down)
    assert await presence.verify(call(signed)) == "presence_unavailable"


async def test_a_grant_is_for_its_subject_even_in_the_same_session() -> None:
    (presence, store, _, _), grant = await grant_for()
    with pytest.raises(PresenceRefused, match="no_grant"):
        await presence.registration_options(SAME_SESSION_OTHER, grant)
    assert await store.credentials(OTHER.subject) == ()


async def test_a_registration_challenge_is_for_its_own_grant() -> None:
    (presence, store, records, _), first = await grant_for()
    options = await presence.registration_options(PERSON, first)
    ticket = await presence.start_step_up(PERSON)
    second = await presence.finish_step_up(PERSON, ticket, records.code(PERSON.subject))
    authenticator = SoftAuthenticator(RP.id, ORIGIN)
    with pytest.raises(PresenceRefused, match="no_challenge"):
        await presence.register(PERSON, second, authenticator.create(options))
    assert await store.credentials(PERSON.subject) == ()


async def test_a_registration_challenge_is_for_its_own_subject() -> None:
    (presence, store, _, clock), grant = await grant_for()
    options = await presence.registration_options(PERSON, grant)
    challenge = base64url_to_bytes(str(options["challenge"]))
    held = await store.take("register", challenge)
    assert held is not None
    await store.hold(
        Pending(
            "register",
            challenge,
            OTHER.subject,
            clock(),
            held.expires_at,
            session=held.session,
            grant=held.grant,
        ),
        8,
    )
    authenticator = SoftAuthenticator(RP.id, ORIGIN)
    with pytest.raises(PresenceRefused, match="no_challenge"):
        await presence.register(PERSON, grant, authenticator.create(options))


async def test_a_registration_challenge_is_spent() -> None:
    (presence, store, _, _), grant = await grant_for()
    options = await presence.registration_options(PERSON, grant)
    await presence.register(
        PERSON, grant, SoftAuthenticator(RP.id, ORIGIN).create(options)
    )
    challenge = base64url_to_bytes(str(options["challenge"]))
    assert await store.look("register", challenge) is None


async def test_a_known_credential_id_is_refused() -> None:
    presence, store, records, _ = presence_kit()
    authenticator = await enroll(presence, records)
    ticket = await presence.start_step_up(PERSON)
    grant = await presence.finish_step_up(PERSON, ticket, records.code(PERSON.subject))
    options = await presence.registration_options(PERSON, grant)
    with pytest.raises(PresenceRefused, match="known_credential"):
        await presence.register(PERSON, grant, authenticator.create(options))
    assert records.coded("presence:enroll")[-1] == ("denied", "known_credential")
    assert len(await store.credentials(PERSON.subject)) == 1


async def test_credentials_per_person_are_bounded() -> None:
    presence, store, records, _ = presence_kit()
    for _ in range(10):
        await enroll(presence, records)
    ticket = await presence.start_step_up(PERSON)
    grant = await presence.finish_step_up(PERSON, ticket, records.code(PERSON.subject))
    with pytest.raises(PresenceRefused, match="too_many_credentials"):
        await presence.registration_options(PERSON, grant)
    assert len(await store.credentials(PERSON.subject)) == 10


async def test_a_refused_step_up_is_captured_with_its_code() -> None:
    presence, _, records, _ = presence_kit()
    ticket = await presence.start_step_up(PERSON)
    with pytest.raises(PresenceRefused):
        await presence.finish_step_up(PERSON, ticket, "wrong")
    assert records.coded("presence:step_up") == [("denied", "step_up_refused")]


@pytest.mark.parametrize(
    ("rp_id", "origin"),
    [
        ("example.test", "http://example.test"),
        ("example.test", "https://other.example.test"),
        ("example.test", "https://example.test/app"),
        ("example.test", "https://example.test?x=1"),
    ],
)
def test_a_relying_party_needs_one_exact_secure_origin(rp_id: str, origin: str) -> None:
    with pytest.raises(ValueError):
        RelyingParty(rp_id, "Desk", origin)


def test_a_relying_party_on_https_or_loopback_is_accepted() -> None:
    assert RelyingParty("example.test", "Desk", "https://example.test").origin
    assert RelyingParty("localhost", "Desk", "http://localhost:8830").origin
