"""What an operator gives a deployed host in its environment."""

from __future__ import annotations

import os
from pathlib import Path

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


def origin_from_environment() -> str:
    return os.environ["BATTEN_APP_ORIGIN"]


def audit_from_environment() -> Path:
    return Path(os.environ["BATTEN_AUDIT_DIRECTORY"])
