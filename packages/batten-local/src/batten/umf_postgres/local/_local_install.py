"""Local PostgreSQL provisioning from a prepared, independently trusted plan."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

import psycopg
from batten.umf_postgres.hosted_tables import read_installation
from pgserver.postgres_server import get_server

from ._prepared_tables import check_binding, describe_prepared_table_migration, install


@dataclass(frozen=True)
class PreparedLocalInstall:
    migration: bytes
    artifact_sha256: str
    binding: bytes
    binding_sha256: str
    approved_digest: str


def install_local(
    data: Path,
    model: Path,
    configuration: dict[str, Any],
    people: dict[str, str],
    memberships: dict[str, list[str]],
    prepared: PreparedLocalInstall,
) -> None:
    if sha256(prepared.binding).hexdigest() != prepared.binding_sha256:
        raise ValueError("prepared table binding digest differs")
    if sha256(prepared.migration).hexdigest() != prepared.artifact_sha256:
        raise ValueError("prepared table artifact digest differs")
    binding = json.loads(prepared.binding)
    description = describe_prepared_table_migration(
        prepared.migration,
        trusted_artifact_digest=prepared.artifact_sha256,
        approved_digest=prepared.approved_digest,
    )
    bundle = description["bundle"]
    if (
        description["fromBundleDigest"] is not None
        or sha256(model.read_bytes()).hexdigest() != bundle["sourceDigest"]
        or configuration != check_binding(bundle, binding)
    ):
        raise ValueError("prepared installation differs from the local application")

    try:
        data.mkdir(parents=True, mode=0o700)
    except FileExistsError:
        raise ValueError(
            "local data directory already exists; no implicit adoption/reset"
        ) from None

    try:
        server = get_server(data / "pgdata", cleanup_mode="stop")
        try:
            with psycopg.connect(server.get_uri(), autocommit=True) as admin:
                install(
                    admin,
                    prepared.migration,
                    binding,
                    artifact_digest=prepared.artifact_sha256,
                    approved=prepared.approved_digest,
                    login=None,
                    people=people,
                    memberships=memberships,
                )
                metadata = read_installation(admin)
            (data / "deployment.json").write_text(json.dumps(metadata))
            fd = os.open(
                data / "host-material.bin", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            with os.fdopen(fd, "wb") as stream:
                stream.write(os.urandom(64))
        finally:
            server.cleanup()
    except BaseException:
        shutil.rmtree(data)
        raise
