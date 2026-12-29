from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from batten.entitlements import PERSON_ID, EntitlementRow
from psycopg import sql

if TYPE_CHECKING:
    from umf_access.unified import AsyncSession

APPLICATION = "application"
FORM = "^(?:" + PERSON_ID.pattern + ")$"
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
        "SELECT {} FROM {} WHERE (subject = ANY(%s) OR "
        "(subject_kind = 'person' AND subject !~ %s)) AND resource_id = ANY(%s)"
    ).format(
        sql.SQL(", ").join(map(sql.Identifier, COLUMNS)), sql.Identifier(schema, table)
    )


def malformed_statement(schema: str, table: str) -> sql.Composed:
    return sql.SQL(
        "SELECT count(*) FROM {} WHERE subject_kind = 'person' AND subject !~ %s"
    ).format(sql.Identifier(schema, table))


def refuse_malformed(found: int, table: str) -> None:
    if found:
        raise ValueError(
            f"{found} person row(s) of {table} name a subject that is not a permanent "
            "person id; rewrite them to ids before the host starts (SD-042)"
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
        cursor = await db.execute(query, (list(subjects), FORM, list(ids)))
        return entitlement_rows(await cursor.fetchall())


async def count_malformed(
    session: AsyncSession | None,
    metadata: Mapping[str, Any],
    table: str,
    identity: Any = None,
) -> int:
    from umf_access.unified import SessionIdentity

    if session is None:
        raise RuntimeError("the tables are not open")
    query = malformed_statement(metadata["bundle"]["configuration"]["schema"], table)
    batch = identity if identity is not None else SessionIdentity("batch", APPLICATION)
    async with session.open(batch) as db:
        cursor = await db.execute(query, (FORM,))
        found = await cursor.fetchone()
    return 0 if found is None else int(found[0])


__all__ = ["batch_subjects", "entitlement_rows", "read_as_batch", "statement"]
