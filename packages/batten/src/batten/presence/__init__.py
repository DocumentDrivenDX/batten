"""Person-only operations and passkeys (CONTRACT-037). Needs the `presence` extra."""

from __future__ import annotations

from batten.presence._client import RelyingParty, credential_ref
from batten.presence._presence import Notice, Presence
from batten.presence._routes import presence_routes
from batten.presence._stepup import LocalStepUp, StepUp
from batten.presence._store import CredentialStore
from batten.presence._values import (
    Credential,
    Pending,
    PresenceRefused,
    challenge_binding,
    inputs_digest,
)

__all__ = [
    "Credential",
    "CredentialStore",
    "LocalStepUp",
    "Notice",
    "Pending",
    "Presence",
    "PresenceRefused",
    "RelyingParty",
    "StepUp",
    "challenge_binding",
    "credential_ref",
    "inputs_digest",
    "presence_routes",
]
