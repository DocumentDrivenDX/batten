"""What an operator gives a deployed host in its environment."""

from __future__ import annotations

import os
from pathlib import Path

from batten.umf_postgres.hosted_tables import host_material
from batten.umf_postgres.signing import decode

from ._credentials import CEILING_SECONDS
from ._deployment import Deployment, load
from ._stores import ledger_key, needs_key
from .identity import TokenVerifier, WorkspaceMe


def verification_from(mode: str, host: str) -> TokenVerifier | None:
    """`token`: the workspace vouches for each request's forwarded token. `headers`: trust the
    Databricks Apps proxy to set the forwarded headers. The operator chooses; there is no
    default, so neither is picked by omission."""
    if mode == "headers":
        return None
    if mode != "token":
        raise ValueError("BATTEN_IDENTITY_VERIFICATION must be headers or token")
    return WorkspaceMe(host.removeprefix("https://").rstrip("/"))


def admit(bundle: Path, deployment: Path) -> Deployment:
    admitted = load(deployment, bundle, os.environ["BATTEN_ENVIRONMENT_SHA256"])
    if os.environ["BATTEN_POSTGRES_RESOURCE"] != admitted.resource:
        raise ValueError("selected PostgreSQL resource differs from deployment")
    return admitted


def key_from_environment(deployment: Deployment) -> bytes | None:
    """The ledger key, read only when the host builds the ledger."""
    if not needs_key(deployment):
        return None
    return ledger_key(os.environ["BATTEN_LEDGER_KEY"])


def material_from_environment(deployment: Deployment) -> bytes | None:
    """The cursor and outcome secrets, read only when the host serves UMF tables. Every
    instance needs the same value."""
    if not deployment.data.tables:
        return None
    return host_material(os.environ["BATTEN_HOST_MATERIAL"])


def identity_key_from_environment(deployment: Deployment) -> str | None:
    """The host's identity key (`BATTEN_IDENTITY_KEY`, from an App secret resource), read only
    when the deployment declares a shared table installation. Set without that declaration, or
    missing with it, the start is refused. No refusal carries the value."""
    try:
        raw: str | None = os.environ["BATTEN_IDENTITY_KEY"]
    except KeyError:
        raw = None
    if not deployment.data.shared:
        if raw is not None:
            raise ValueError(
                "BATTEN_IDENTITY_KEY is set but the deployment declares no shared installation"
            )
        return None
    if not raw:
        raise ValueError("BATTEN_IDENTITY_KEY required for a shared table installation")
    decode(raw)
    return raw


def authors_from_environment() -> tuple[str, ...]:
    """Identities that wrote the release, comma separated; none when unset."""
    try:
        raw = os.environ["BATTEN_MANIFEST_AUTHORS"]
    except KeyError:
        return ()
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def verifier_from_environment() -> TokenVerifier | None:
    return verification_from(
        os.environ["BATTEN_IDENTITY_VERIFICATION"], os.environ["DATABRICKS_HOST"]
    )


def token_seconds_from_environment() -> float:
    """The longest a person's token is held for one request; 900 seconds when unset."""
    try:
        raw = os.environ["BATTEN_PERSON_TOKEN_SECONDS"]
    except KeyError:
        return CEILING_SECONDS
    if not raw.isascii() or not raw.isdecimal() or not 0 < int(raw) <= 3600:
        raise ValueError("BATTEN_PERSON_TOKEN_SECONDS must be from 1 to 3600")
    return float(raw)


def origin_from_environment() -> str:
    return os.environ["BATTEN_APP_ORIGIN"]


def audit_from_environment() -> Path:
    return Path(os.environ["BATTEN_AUDIT_DIRECTORY"])
