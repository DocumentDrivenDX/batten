"""Passkey ceremonies and the gate's verifier (CONTRACT-037 rules 3 to 5)."""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta

from batten.contracts import Actor, Observations, OperationCall
from batten.presence._client import (
    RelyingParty,
    admitted,
    capture,
    client_challenge,
    credential_ref,
)
from batten.presence._stepup import StepUp
from batten.presence._store import CredentialStore
from batten.presence._values import (
    CHALLENGE_SECONDS,
    GRANT_SECONDS,
    MAX_CREDENTIALS,
    MAX_PENDING,
    MAX_PENDING_GRANTS,
    Credential,
    Pending,
    PresenceRefused,
    challenge_binding,
    hashed,
    inputs_digest,
)
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    base64url_to_bytes,
    bytes_to_base64url,
    options_to_json_dict,
    parse_authentication_credential_json,
    parse_authenticator_data,
    parse_registration_credential_json,
)
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

Notice = Callable[[str, str, str], None]
"""`notice(event, subject, credential)`: `enrolled`, `suspect` or `removed`, for the
application to tell the person and an owner. The credential is its `credential_ref`."""

MALFORMED = (WebAuthnException, ValueError, KeyError, TypeError)


def _person(actor: Actor) -> None:
    if actor.kind != "person" or actor.delegation is not None or not actor.session:
        raise PresenceRefused("person_only")


def _session(actor: Actor) -> bytes:
    return hashed(actor.session or "")


def _descriptors(
    credentials: tuple[Credential, ...],
) -> list[PublicKeyCredentialDescriptor]:
    known = {t.value for t in AuthenticatorTransport}
    return [
        PublicKeyCredentialDescriptor(
            id=c.id,
            transports=[AuthenticatorTransport(t) for t in c.transports if t in known],
        )
        for c in credentials
    ]


class Presence:
    """Enrollment, challenges and verification for one application. It is the host's
    `PresenceVerifier`; its ceremonies are reached only through the browser routes.
    Every enrollment, refusal, suspect credential and removal is captured, and the
    `notice` is called for each enrollment, suspect credential and removal."""

    def __init__(
        self,
        *,
        application: str,
        relying_party: RelyingParty,
        store: CredentialStore,
        step_up: StepUp,
        observations: Observations,
        notice: Notice,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._application, self._rp, self._store = application, relying_party, store
        self._step_up, self._observations = step_up, observations
        self._notice, self._now = notice, now

    async def verify(self, call: OperationCall) -> str | None:
        """`None` to admit; `presence_unavailable` when the store fails."""
        try:
            await self._verify(call)
        except PresenceRefused as refused:
            return refused.code
        except MALFORMED:
            return "presence_invalid"
        except Exception:
            return "presence_unavailable"
        return None

    async def _verify(self, call: OperationCall) -> None:
        _person(call.actor)
        credential = parse_authentication_credential_json(dict(call.presence or {}))
        challenge = client_challenge(credential.response.client_data_json)
        if len(challenge) != 64:
            raise PresenceRefused("presence_invalid")
        pending = await self._store.take("assert", challenge[:32])
        digest = inputs_digest(call.operation, call.inputs)
        binding = challenge_binding(
            self._application, call.actor.subject, call.operation, digest
        )
        if (
            pending is None
            or pending.expires_at <= self._now()
            or pending.subject != call.actor.subject
            or not hmac.compare_digest(pending.session, _session(call.actor))
            or pending.operation != call.operation
            or not hmac.compare_digest(pending.digest, digest)
            or not hmac.compare_digest(challenge[32:], binding)
        ):
            raise PresenceRefused("presence_invalid")
        stored = await self._store.credential(credential.raw_id)
        if stored is None or not stored.usable or stored.subject != pending.subject:
            raise PresenceRefused("presence_invalid")
        verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=self._rp.id,
            expected_origin=self._rp.origin,
            credential_public_key=stored.public_key,
            credential_current_sign_count=0,
            require_user_verification=True,
        )
        count = parse_authenticator_data(
            credential.response.authenticator_data
        ).sign_count
        if (count or stored.sign_count) and count <= stored.sign_count:
            await self._suspect(call.actor, stored)
            raise PresenceRefused("presence_invalid")
        if not await self._store.used(stored.id, stored.sign_count, count, self._now()):
            raise PresenceRefused("presence_invalid")
        admitted(stored.id, challenge, digest)

    async def _suspect(self, actor: Actor, stored: Credential) -> None:
        await self._store.mark_suspect(stored.id)
        await capture(
            self._observations,
            actor,
            "presence:suspect",
            "denied",
            "counter_rollback",
            stored.id,
        )
        await self._tell(actor, "suspect", stored)

    async def _tell(self, actor: Actor, event: str, stored: Credential) -> None:
        try:
            self._notice(event, stored.subject, credential_ref(stored.id))
        except Exception:
            await capture(
                self._observations,
                actor,
                "presence:notice",
                "denied",
                "notice_failed",
                stored.id,
            )

    async def challenge(
        self, actor: Actor, operation: str, inputs: Mapping[str, object]
    ) -> dict[str, object]:
        """WebAuthn request options for one person-only call with exactly these inputs,
        from this session."""
        _person(actor)
        mine = await self._store.credentials(actor.subject)
        if not mine:
            raise PresenceRefused("no_credential")
        digest = inputs_digest(operation, inputs)
        nonce = secrets.token_bytes(32)
        now = self._now()
        await self._store.hold(
            Pending(
                "assert",
                nonce,
                actor.subject,
                now,
                now + timedelta(seconds=CHALLENGE_SECONDS),
                session=_session(actor),
                operation=operation,
                digest=digest,
            ),
            MAX_PENDING,
        )
        options = generate_authentication_options(
            rp_id=self._rp.id,
            challenge=nonce
            + challenge_binding(self._application, actor.subject, operation, digest),
            timeout=CHALLENGE_SECONDS * 1000,
            allow_credentials=_descriptors(mine),
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        return dict(options_to_json_dict(options))

    async def start_step_up(self, actor: Actor) -> str:
        _person(actor)
        return await self._step_up.start(actor)

    async def finish_step_up(self, actor: Actor, ticket: str, proof: str) -> str:
        """An enrollment grant, after the step-up named by `ticket` is finished."""
        try:
            _person(actor)
            if not await self._step_up.finish(actor, ticket, proof):
                raise PresenceRefused("step_up_refused")
        except PresenceRefused as refused:
            await capture(
                self._observations, actor, "presence:step_up", "denied", refused.code
            )
            raise
        grant = secrets.token_bytes(32)
        now = self._now()
        await self._store.hold(
            Pending(
                "grant",
                hashed(grant),
                actor.subject,
                now,
                now + timedelta(seconds=GRANT_SECONDS),
                session=_session(actor),
            ),
            MAX_PENDING_GRANTS,
        )
        await capture(self._observations, actor, "presence:step_up", "succeeded")
        return bytes_to_base64url(grant)

    async def _granted(self, actor: Actor, grant: str, *, spend: bool) -> Pending:
        _person(actor)
        key = hashed(base64url_to_bytes(grant))
        found = await (
            self._store.take("grant", key) if spend else self._store.look("grant", key)
        )
        if (
            found is None
            or found.expires_at <= self._now()
            or found.subject != actor.subject
            or not hmac.compare_digest(found.session, _session(actor))
        ):
            raise PresenceRefused("no_grant")
        return found

    async def registration_options(self, actor: Actor, grant: str) -> dict[str, object]:
        found = await self._granted(actor, grant, spend=False)
        mine = await self._store.credentials(actor.subject)
        if len(mine) >= MAX_CREDENTIALS:
            raise PresenceRefused("too_many_credentials")
        challenge = secrets.token_bytes(32)
        await self._store.hold(
            Pending(
                "register",
                challenge,
                actor.subject,
                self._now(),
                found.expires_at,
                session=found.session,
                grant=found.key,
            ),
            MAX_PENDING,
        )
        options = generate_registration_options(
            rp_id=self._rp.id,
            rp_name=self._rp.name,
            user_name=actor.subject,
            user_id=hashed(f"{self._application}\n{actor.subject}"),
            user_display_name=actor.subject,
            challenge=challenge,
            timeout=GRANT_SECONDS * 1000,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=_descriptors(mine),
        )
        return dict(options_to_json_dict(options))

    async def register(
        self, actor: Actor, grant: str, response: Mapping[str, object]
    ) -> str:
        """Verify an authenticator's attestation and store its credential; the grant is
        spent whatever the outcome. Returns the credential id, base64url."""
        try:
            credential = await self._register(actor, grant, response)
        except PresenceRefused as refused:
            await capture(
                self._observations, actor, "presence:enroll", "denied", refused.code
            )
            raise
        await capture(
            self._observations,
            actor,
            "presence:enroll",
            "succeeded",
            credential=credential.id,
        )
        await self._tell(actor, "enrolled", credential)
        return bytes_to_base64url(credential.id)

    async def _register(
        self, actor: Actor, grant: str, response: Mapping[str, object]
    ) -> Credential:
        found = await self._granted(actor, grant, spend=True)
        try:
            parsed = parse_registration_credential_json(dict(response))
            challenge = client_challenge(parsed.response.client_data_json)
        except MALFORMED as error:
            raise PresenceRefused("attestation_invalid") from error
        pending = await self._store.take("register", challenge)
        if (
            pending is None
            or pending.subject != actor.subject
            or not hmac.compare_digest(pending.grant, found.key)
        ):
            raise PresenceRefused("no_challenge")
        try:
            verified = verify_registration_response(
                credential=parsed,
                expected_challenge=challenge,
                expected_rp_id=self._rp.id,
                expected_origin=self._rp.origin,
                require_user_verification=True,
            )
        except MALFORMED as error:
            raise PresenceRefused("attestation_invalid") from error
        credential = Credential(
            id=verified.credential_id,
            subject=actor.subject,
            public_key=verified.credential_public_key,
            sign_count=verified.sign_count,
            created_at=self._now(),
            transports=tuple(t.value for t in parsed.response.transports or ()),
        )
        if not await self._store.add(credential):
            raise PresenceRefused("known_credential")
        return credential

    async def remove(self, operator: Actor, credential_id: bytes) -> bool:
        """Remove a credential at once, as the operator; captured and announced."""
        stored = await self._store.credential(credential_id)
        if stored is None or stored.removed_at is not None:
            return False
        await self._store.remove(credential_id, self._now())
        await capture(
            self._observations,
            operator,
            "presence:remove",
            "succeeded",
            credential=credential_id,
        )
        await self._tell(operator, "removed", stored)
        return True
