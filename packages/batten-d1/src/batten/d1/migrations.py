"""Deployment-side installation and forward migration of prepared D1 artifacts."""

import hashlib
import json
from collections.abc import Sequence

from . import D1Artifact, D1Database
from ._values import batch_rows

_MAX_BYTES = 256 * 1024
_MAX_STATEMENTS = 100
_MAX_SQL_BYTES = 100_000


class D1InstallationError(ValueError):
    """The prepared deployment artifact or installed schema differs from its pins."""


def _migration_statements(
    payload: bytes, digest: str, predecessor: D1Artifact, successor: D1Artifact
) -> tuple[str, ...]:
    if (
        type(payload) is not bytes
        or not 0 < len(payload) <= _MAX_BYTES
        or hashlib.sha256(payload).hexdigest() != digest
    ):
        raise D1InstallationError("D1 migration digest differs")
    try:
        raw = json.loads(payload)
    except (ValueError, RecursionError):
        raise D1InstallationError("invalid prepared D1 migration") from None
    expected = {
        "version": "umf.d1-migration/1",
        "policy": predecessor.policy,
        "module": predecessor.module,
        "previousSourceSha256": predecessor.source_digest,
        "sourceSha256": successor.source_digest,
        "previousHead": predecessor.head,
        "head": successor.head,
        "guard": successor.guard,
    }
    if (
        predecessor.module != successor.module
        or predecessor.policy != successor.policy
        or predecessor.head == successor.head
        or type(raw) is not dict
        or raw.keys() != {*expected, "statements"}
        or any(raw[key] != value for key, value in expected.items())
    ):
        raise D1InstallationError("D1 migration endpoints differ")
    return _validated_sql(raw["statements"], minimum=4)


def _validated_sql(statements: object, *, minimum: int) -> tuple[str, ...]:
    if (
        not isinstance(statements, (list, tuple))
        or not minimum <= len(statements) <= _MAX_STATEMENTS
        or any(
            type(sql) is not str or not 0 < len(sql.encode()) <= _MAX_SQL_BYTES
            for sql in statements
        )
    ):
        raise D1InstallationError("D1 deployment statements differ")
    return tuple(statements)


async def _run(
    database: D1Database, artifact: D1Artifact, statements: Sequence[str]
) -> str:
    batch = [database.prepare(sql) for sql in (*statements, artifact.guard)]
    results = await database.batch(batch)
    if len(results) != len(batch) or batch_rows(results[-1]) != [
        {"head": artifact.head}
    ]:
        raise D1InstallationError("D1 installed schema or head differs")
    return artifact.head


async def install_prepared_d1(database: D1Database, artifact: D1Artifact) -> str:
    """Apply initial DDL using an operator-owned atomic primary binding."""
    return await _run(database, artifact, _validated_sql(artifact.schema, minimum=3))


async def inspect_prepared_d1(database: D1Database, artifact: D1Artifact) -> str:
    """Verify an expected schema and head through a fresh primary binding."""
    return await _run(database, artifact, ())


async def apply_prepared_d1_migration(
    database: D1Database,
    payload: bytes,
    *,
    expected_sha256: str,
    predecessor: D1Artifact,
    successor: D1Artifact,
) -> str:
    """Apply once in an atomic primary batch. Inspect the head after a lost reply."""
    statements = _migration_statements(payload, expected_sha256, predecessor, successor)
    return await _run(database, successor, statements)


__all__ = [
    "D1InstallationError",
    "apply_prepared_d1_migration",
    "inspect_prepared_d1",
    "install_prepared_d1",
]
