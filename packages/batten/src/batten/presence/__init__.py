"""Person-only operations and passkeys (CONTRACT-037). Needs the `presence` extra."""

from __future__ import annotations

from batten.presence._presence import Presence, RelyingParty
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
    "Pending",
    "Presence",
    "PresenceRefused",
    "RelyingParty",
    "StepUp",
    "challenge_binding",
    "inputs_digest",
    "presence_routes",
]
