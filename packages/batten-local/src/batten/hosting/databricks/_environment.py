from __future__ import annotations

import os
from pathlib import Path

from batten.asgi import CorsPolicy
from batten.umf_postgres.hosted_tables import host_material
from batten.umf_postgres.signing import decode

from ._credentials import CEILING_SECONDS
from ._deployment import LOCK, OPERATOR, Deployment, check_installed, load
from ._stores import ledger_key, needs_key
from .identity import TokenVerifier, WorkspaceMe


def verification_from(mode: str, host: str) -> TokenVerifier | None:
    if mode == "headers":
        return None
    if mode != "token":
        raise ValueError("BATTEN_IDENTITY_VERIFICATION must be headers or token")
    return WorkspaceMe(host.removeprefix("https://").rstrip("/"))


def admit(bundle: Path, deployment: Path, profile: str = LOCK) -> Deployment:
    admitted = load(deployment, bundle, os.environ["BATTEN_ENVIRONMENT_SHA256"])
    if os.environ["BATTEN_POSTGRES_RESOURCE"] != admitted.resource:
        raise ValueError("selected PostgreSQL resource differs from deployment")
    check_installed(admitted.wheels, admitted.install, profile)
    return admitted


def admit_operator(bundle: Path, deployment: Path) -> Deployment:
    return admit(bundle, deployment, OPERATOR)


def key_from_environment(deployment: Deployment) -> bytes | None:
    if not needs_key(deployment):
        return None
    return ledger_key(os.environ["BATTEN_LEDGER_KEY"])


def material_from_environment(deployment: Deployment) -> bytes | None:
    if not deployment.data.tables:
        return None
    return host_material(os.environ["BATTEN_HOST_MATERIAL"])


def identity_key_from_environment(deployment: Deployment) -> str | None:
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


def cors_from_environment() -> CorsPolicy | None:
    try:
        origins: str | None = os.environ["BATTEN_CORS_ORIGINS"]
    except KeyError:
        origins = None
    try:
        credentials: str | None = os.environ["BATTEN_CORS_CREDENTIALS"]
    except KeyError:
        credentials = None
    if origins is None:
        if credentials is not None:
            raise ValueError(
                "BATTEN_CORS_CREDENTIALS is set without BATTEN_CORS_ORIGINS"
            )
        return None
    return CorsPolicy.declared(origins, "false" if credentials is None else credentials)
