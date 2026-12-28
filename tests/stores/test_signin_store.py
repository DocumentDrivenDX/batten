from __future__ import annotations

import asyncio
import base64
import secrets
from dataclasses import replace
from datetime import timedelta

import psycopg
import pytest
from batten.hosting.signin import (
    CredentialError,
    NewSession,
    RenewalClaim,
    RenewalKeys,
    RenewalStatus,
    Session,
    digest,
)
from batten.secrets import Secret
from psycopg import sql
from signin_support import APP, ISSUER, OTHER, START, Family, handle, register
from signin_support import family as family


async def test_attempts_are_single_use_tenant_and_issuer_bound(family: Family) -> None:
    await register(family.first)
    await register(family.first, OTHER)
    await register(family.other)
    state = handle()
    assert await family.first.create_attempt(
        state, ISSUER, "nonce", "verifier", "/inside"
    )
    assert await family.other.consume_attempt(state, ISSUER) is None
    assert await family.second.consume_attempt(state, OTHER) is None
    results = await asyncio.gather(
        *(
            store.consume_attempt(state, ISSUER)
            for store in (family.first, family.second)
        )
    )
    found = [item for item in results if item is not None]
    assert len(found) == 1
    assert found[0].nonce == "nonce"
    assert found[0].return_path == "/inside"
    expired = handle()
    assert await family.first.create_attempt(expired, ISSUER, "nonce", "verifier", "/")
    family.advance(601)
    await family.second.cleanup()
    assert await family.first.consume_attempt(expired, ISSUER) is None


async def test_session_scope_roles_and_idle_touches(family: Family) -> None:
    await register(family.first)
    await register(family.first, OTHER)
    await register(family.other)
    with pytest.raises(ValueError):
        await family.second.register_issuer(ISSUER, "changed-client", ())
    session = await family.create(
        email="same@example.test", email_verified=True, groups=("group",)
    )
    assert await family.other.identify(session) == "no_session"
    assert await family.other.end_session(session) is None
    assert await family.second.identify("malformed") == "malformed"
    await family.first.configure_roles(
        ISSUER,
        ("member",),
        {"group": ("member", "staff")},
        {"invented-subject": ("staff",)},
    )
    result = await family.second.identify(session)
    assert isinstance(result, Session)
    assert result.roles == ("member",)
    assert result.email == "same@example.test"
    assert result.last_seen == START
    family.advance(59)
    assert await family.second.identify(session) == result
    family.advance(1)
    refreshed = await family.first.identify(session)
    assert isinstance(refreshed, Session)
    assert refreshed.last_seen == START + timedelta(minutes=1)
    assert refreshed.idle_expires_at == result.idle_expires_at + timedelta(minutes=1)
    await family.first.configure_roles(ISSUER, ("member",), {}, {})
    refreshed = await family.second.identify(session)
    assert isinstance(refreshed, Session)
    assert refreshed.roles == ()
    other = handle()
    assert await family.first.create_session(
        other, NewSession(OTHER, "invented-subject", email="same@example.test")
    )
    assert await family.second.end_person(ISSUER, "invented-subject")
    assert await family.first.identify(session) == "session_ended"
    assert isinstance(await family.second.identify(other), Session)


async def test_rotation_and_shared_generation_claim(family: Family) -> None:
    await register(family.first)
    session = await family.create()
    initial = await family.stored(session)
    if initial is not None:
        assert initial[0] == digest(session)
        assert b"invented-credential" not in initial[1]
        assert initial[2:4] == ("v1", digest("invented-nonce"))
    claims = await asyncio.gather(
        family.first.claim(session, 0), family.second.claim(session, 0)
    )
    leader = next(item for item in claims if isinstance(item, RenewalClaim))
    assert sum(isinstance(item, RenewalClaim) for item in claims) == 1
    assert RenewalStatus(0, "claimed") in claims
    assert leader.credential == "invented-credential"
    assert leader.initial_nonce_hash == digest("invented-nonce")
    assert "invented-credential" not in repr(leader)
    assert not await family.second.complete(
        session, replace(leader, owner="different-owner"), "success", "wrong"
    )
    assert await family.second.complete(session, leader, "success", "rotated-invented")
    assert await family.first.claim(session, 0) == RenewalStatus(1, "ready")
    assert not await family.first.complete(session, leader, "success", "stale")
    persisted = await family.stored(session)
    if persisted is not None:
        assert persisted[2] == "v2"
        assert persisted[4:6] == (1, "ready")
    next_claim = await family.retired.claim(session, 1)
    assert isinstance(next_claim, RenewalClaim)
    assert next_claim.credential == "rotated-invented"
    assert await family.retired.complete(session, next_claim, "success")
    assert await family.second.renewal_status(session) == RenewalStatus(2, "ready")


@pytest.mark.parametrize("abandoned", [False, True])
async def test_uncertain_generation_survives_across_replicas(
    family: Family, abandoned: bool
) -> None:
    await register(family.first)
    session = await family.create()
    claim = await family.first.claim(session, 0)
    assert isinstance(claim, RenewalClaim)
    if abandoned:
        family.advance(31)
        await family.second.cleanup()
    else:
        assert await family.first.complete(session, claim, "uncertain")
    assert await family.second.claim(session, 0) == RenewalStatus(0, "uncertain")
    assert not await family.first.complete(session, claim, "success", "late")
    assert await family.retired.renewal_status(session) == RenewalStatus(0, "uncertain")
    assert isinstance(await family.second.identify(session), Session)
    persisted = await family.stored(session)
    if persisted is not None:
        assert persisted[1] is not None
        assert persisted[5] == "uncertain"


async def test_retryable_and_definitive_failures(family: Family) -> None:
    await register(family.first)
    session = await family.create()
    claim = await family.first.claim(session, 0)
    assert isinstance(claim, RenewalClaim)
    assert await family.first.complete(session, claim, "retryable")
    retry = await family.second.claim(session, 0)
    assert isinstance(retry, RenewalClaim)
    assert retry.owner != claim.owner
    assert not await family.first.complete(session, claim, "success", "stale")
    assert await family.second.complete(session, retry, "definitive")
    assert await family.first.identify(session) == "session_ended"
    persisted = await family.stored(session)
    if persisted is not None:
        assert persisted[1:4] == (None, None, None)
        assert persisted[6] == "renewal_failed"


@pytest.mark.parametrize(
    "reason",
    ["sign_out", "replaced", "expired", "evicted", "person_end", "issuer_removed"],
)
async def test_end_clears_credential_and_fences_completion(
    family: Family, reason: str
) -> None:
    await register(family.first)
    session = await family.create(idle=timedelta(seconds=90))
    claim = await family.first.claim(session, 0)
    assert isinstance(claim, RenewalClaim)
    if reason == "sign_out":
        revoked = await family.second.end_session(session)
        assert revoked is not None and revoked.credential == claim.credential
    elif reason == "replaced":
        assert await family.second.create_session(
            handle(), NewSession(ISSUER, "another-subject"), previous=session
        )
    elif reason == "expired":
        family.advance(91)
        await family.second.cleanup()
    elif reason == "evicted":
        for _ in range(20):
            family.advance(1)
            await family.create()
    elif reason == "person_end":
        assert len(await family.second.end_person(ISSUER, "invented-subject")) == 1
    else:
        state = handle()
        assert await family.first.create_attempt(
            state, ISSUER, "nonce", "verifier", "/"
        )
        assert len(await family.second.remove_issuer(ISSUER)) == 1
        assert await family.first.consume_attempt(state, ISSUER) is None
        assert not await family.first.create_session(
            handle(), NewSession(ISSUER, "subject")
        )
    expected = "issuer_removed" if reason == "issuer_removed" else "session_ended"
    assert await family.first.identify(session) == expected
    assert not await family.first.complete(
        session, claim, "success", "returned-after-end"
    )
    assert await family.second.end_session(session) is None
    persisted = await family.stored(session)
    if persisted is not None:
        assert persisted[1:4] == (None, None, None)
        assert persisted[5:7] == ("ended", reason)


async def test_retired_key_fails_closed_and_disabled_renewal_is_absent(
    family: Family,
) -> None:
    await register(family.first)
    session = await family.create()
    assert await family.retired.claim(session, 0) == RenewalStatus(0, "renewal_failed")
    assert await family.first.identify(session) == "session_ended"
    disabled = await family.create(renewal=None, initial_nonce=None)
    assert await family.second.claim(disabled, 0) == RenewalStatus(0, "absent")
    assert isinstance(await family.second.identify(disabled), Session)


async def test_keyring_external_configuration_and_authenticated_context() -> None:
    class Secrets:
        async def resolve(self, purpose: str) -> Secret:
            return Secret(purpose, base64.b64encode(secrets.token_bytes(32)).decode())

    keys = await RenewalKeys.from_secrets(
        Secrets(), "active", {"active": "renewal-key"}
    )
    sealed = keys.seal(APP, digest("session"), ISSUER, "fabricated")
    assert keys.open(APP, digest("session"), ISSUER, sealed) == "fabricated"
    assert keys.seal(APP, digest("session"), ISSUER, "fabricated") != sealed
    for app, session, issuer in (
        ("other.app", "session", ISSUER),
        (APP, "other", ISSUER),
        (APP, "session", OTHER),
    ):
        with pytest.raises(CredentialError):
            keys.open(app, digest(session), issuer, sealed)
    with pytest.raises(CredentialError):
        keys.open(
            APP,
            digest("session"),
            ISSUER,
            replace(
                sealed,
                ciphertext=sealed.ciphertext[:-1] + bytes([sealed.ciphertext[-1] ^ 1]),
            ),
        )
    with pytest.raises(CredentialError):
        RenewalKeys("missing", {})


@pytest.mark.integration
@pytest.mark.parametrize("family", ["postgres"], indirect=True)
async def test_postgres_grants_and_set_once(family: Family) -> None:
    assert (
        family.admin is not None
        and family.runtime is not None
        and family.schema is not None
    )
    await register(family.first)
    session = await family.create()
    for table, change in (
        ("sign_in_sessions", "subject='other'"),
        ("sign_in_issuers", "allowed_roles=ARRAY['other']"),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with await psycopg.AsyncConnection.connect(family.runtime) as conn:
                await conn.execute(
                    sql.SQL("SET LOCAL ROLE {}").format(
                        sql.Identifier(family.schema + "_runtime")
                    )
                )
                await conn.execute(
                    sql.SQL("UPDATE {}.{} SET " + change).format(
                        sql.Identifier(family.schema), sql.Identifier(table)
                    )
                )
    await family.first.end_session(session)
    with pytest.raises(psycopg.errors.RestrictViolation):
        async with await psycopg.AsyncConnection.connect(family.admin) as conn:
            await conn.execute(
                sql.SQL("UPDATE {}.sign_in_sessions SET ended_reason='other'").format(
                    sql.Identifier(family.schema)
                )
            )
    family.advance(31 * 86400)
    await family.first.sweep()
    assert await family.stored(session) is None


async def test_expiry_on_access_and_sweep(family: Family) -> None:
    await register(family.first)
    session = await family.create(maximum=timedelta(seconds=10))
    family.advance(10)
    assert await family.second.identify(session) == "session_expired"
    assert await family.first.renewal_status(session) == RenewalStatus(
        0, "session_ended"
    )
    row = await family.stored(session)
    assert row is not None and row[1:4] == (None, None, None)
    family.advance(31 * 86400)
    await family.first.sweep()
    assert await family.second.identify(session) == "no_session"
    assert await family.stored(session) is None


async def test_claim_cannot_complete_for_another_session(family: Family) -> None:
    await register(family.first)
    first, second = await family.create(), await family.create()
    a = await family.first.claim(first, 0)
    b = await family.second.claim(second, 0)
    assert isinstance(a, RenewalClaim) and isinstance(b, RenewalClaim)
    assert not await family.second.complete(second, a, "success", "wrong")
    assert await family.first.complete(first, a, "success")
    assert await family.second.complete(second, b, "success")


async def test_authentication_failure_ends_a_session_and_erases_credential(
    family: Family,
) -> None:
    await register(family.first)
    session = await family.create()
    await family.corrupt(session)
    assert await family.second.claim(session, 0) == RenewalStatus(0, "renewal_failed")
    assert await family.first.identify(session) == "session_ended"
    row = await family.stored(session)
    assert (
        row is not None
        and row[1:4] == (None, None, None)
        and row[6] == "renewal_failed"
    )


async def test_no_renewal_key_cannot_store_a_credential() -> None:
    from batten.hosting.signin import MemorySignInStore

    store = MemorySignInStore(APP)
    await register(store)
    session = handle()
    with pytest.raises(CredentialError):
        await store.create_session(
            session,
            NewSession(ISSUER, "invented", renewal="fabricated", initial_nonce="nonce"),
        )
    assert await store.identify(session) == "no_session"


@pytest.mark.integration
@pytest.mark.parametrize("family", ["postgres"], indirect=True)
async def test_claim_cannot_escape_an_uncommitted_shared_transaction(
    family: Family,
) -> None:
    from batten.postgres.signin import PostgresSignInStore

    await register(family.first)
    session = await family.create()
    assert isinstance(family.first, PostgresSignInStore)
    source = family.first._source

    async def work(cur) -> None:
        with (
            source.sharing(cur),
            pytest.raises(ValueError, match="committed transaction"),
        ):
            await family.first.claim(session, 0)

    await source.run(work)
    assert await family.second.renewal_status(session) == RenewalStatus(0, "ready")


async def test_role_union_and_each_shared_revocation(family: Family) -> None:
    await register(family.first)
    session = await family.create(groups=("group",))
    without_groups = await family.create()
    await family.first.configure_roles(
        ISSUER,
        ("member", "staff"),
        {"group": ("member",)},
        {"invented-subject": ("staff",)},
    )
    grouped = await family.second.identify(session)
    ungrouped = await family.second.identify(without_groups)
    assert isinstance(grouped, Session) and grouped.roles == ("member", "staff")
    assert isinstance(ungrouped, Session) and ungrouped.roles == ("staff",)
    await family.first.configure_roles(
        ISSUER, ("member", "staff"), {"group": ("member",)}, {}
    )
    grouped = await family.second.identify(session)
    ungrouped = await family.second.identify(without_groups)
    assert isinstance(grouped, Session) and grouped.roles == ("member",)
    assert isinstance(ungrouped, Session) and ungrouped.roles == ()
    await family.first.configure_roles(ISSUER, ("staff",), {"group": ("member",)}, {})
    grouped = await family.second.identify(session)
    assert isinstance(grouped, Session) and grouped.roles == ()


def test_key_version_is_authenticated_even_for_the_same_key_bytes() -> None:
    key = secrets.token_bytes(32)
    keys = RenewalKeys("active", {"active": key, "previous": key})
    sealed = keys.seal(APP, digest("session"), ISSUER, "fabricated")
    with pytest.raises(CredentialError):
        keys.open(APP, digest("session"), ISSUER, replace(sealed, version="previous"))
