from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from batten.entitlements import EntitlementRow
from psycopg import sql

if TYPE_CHECKING:
    from umf_access.unified import AsyncSession

APPLICATION = "application"
COLUMNS = (
    "subject_kind",
    "subject",
    "action",
    "resource_kind",
    "resource_id",
    "effect",
    "expires_at",
)


def statement(schema: str, table: str) -> sql.Composed:
    return sql.SQL(
        "SELECT {} FROM {} WHERE subject = ANY(%s) AND resource_id = ANY(%s)"
    ).format(
        sql.SQL(", ").join(map(sql.Identifier, COLUMNS)), sql.Identifier(schema, table)
    )


def entitlement_rows(found: Sequence[Sequence[Any]]) -> list[EntitlementRow]:
    return [EntitlementRow(*row) for row in found]


def batch_subjects(metadata: Mapping[str, Any], declared: bool) -> dict[str, str]:
    if not declared:
        return {}
    return {APPLICATION: metadata["bundle"]["configuration"]["batchRole"]}


async def read_as_batch(
    session: AsyncSession | None,
    metadata: Mapping[str, Any],
    table: str,
    subjects: Collection[str],
    ids: Collection[str],
    identity: Any = None,
) -> list[EntitlementRow]:
    from umf_access.unified import SessionIdentity

    if session is None:
        raise RuntimeError("the tables are not open")
    query = statement(metadata["bundle"]["configuration"]["schema"], table)
    batch = identity if identity is not None else SessionIdentity("batch", APPLICATION)
    async with session.open(batch) as db:
        cursor = await db.execute(query, (list(subjects), list(ids)))
        return entitlement_rows(await cursor.fetchall())


__all__ = ["batch_subjects", "entitlement_rows", "read_as_batch", "statement"]
