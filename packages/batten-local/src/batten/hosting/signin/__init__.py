"""Verify OpenID Connect ID tokens (RS256 only) and keep an issuer's keys.

Calls to an issuer use the standard library over TLS checked against the locked certifi
bundle, or the operator's CA bundle. No redirect is followed. Proxy settings are read from
the environment as urllib reads them: HTTPS_PROXY and NO_PROXY are honoured (and, on
macOS, the system proxy settings). The proxy only tunnels: TLS runs end to end and the
issuer's certificate is checked against the same bundle, so a proxy that inspects TLS
works only with an operator bundle that holds its root.
"""

from __future__ import annotations

from ._issuer import Endpoints, Failure, Issuer
from ._memory import MemorySignInData, MemorySignInStore
from ._store import (
    Attempt,
    CredentialError,
    EndReason,
    NewSession,
    Outcome,
    RenewalClaim,
    RenewalKeys,
    RenewalRecord,
    RenewalStatus,
    RenewalStore,
    Revocation,
    SealedCredential,
    Session,
    SignInStore,
    StoredSession,
    claim_record,
    complete_record,
    digest,
    handle_hash,
    new_record,
    revocation,
)
from ._token import IdToken, Refused
from ._transport import Answer, Transport, TransportError, https_transport

__all__ = [
    "Answer",
    "Endpoints",
    "Failure",
    "IdToken",
    "Issuer",
    "MemorySignInData",
    "MemorySignInStore",
    "Refused",
    "Attempt",
    "CredentialError",
    "EndReason",
    "NewSession",
    "Outcome",
    "RenewalClaim",
    "RenewalKeys",
    "RenewalRecord",
    "RenewalStatus",
    "RenewalStore",
    "Revocation",
    "SealedCredential",
    "Session",
    "SignInStore",
    "StoredSession",
    "Transport",
    "TransportError",
    "claim_record",
    "complete_record",
    "digest",
    "handle_hash",
    "new_record",
    "https_transport",
    "revocation",
]