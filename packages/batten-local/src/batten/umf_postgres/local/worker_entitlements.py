from __future__ import annotations

from collections.abc import Callable, Collection

from batten.contracts import Actor, Execution
from batten.entitlements import EntitlementRow, EntitlementSettings, EntitlementSource
from batten.umf_postgres.entitlement_rows import FORM, entitlement_rows, statement

from . import settled
from .app_worker import AppWorkerPostgres


def worker_entitlements(
    settings: EntitlementSettings | None,
    worker: Execution,
    groups: Callable[[Actor], Collection[str] | None],
    person: Callable[[Actor], str | None],
) -> EntitlementSource | None:
    if settings is None:
        return None
    if not isinstance(worker, AppWorkerPostgres):
        raise ValueError("entitlements need the prepared PostgreSQL worker")
    if settings.grants not in worker.records:
        raise ValueError(
            f"invalid_declaration: the release has no record {settings.grants}"
        )
    worker.queries |= settings.resolves
    query = statement("app_data", settings.grants)

    def read(subjects: list[str], ids: list[str]) -> list[EntitlementRow]:
        with worker.session(autocommit=True) as db, db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout = '20s'")
            db.execute("SET LOCAL ROLE batten_guard_batch")
            db.execute("SET LOCAL search_path = pg_catalog")
            return entitlement_rows(db.execute(query, (subjects, FORM, ids)).fetchall())

    async def rows(
        subjects: Collection[str], ids: Collection[str]
    ) -> list[EntitlementRow]:
        return await settled(lambda: read(list(subjects), list(ids)))

    return EntitlementSource(settings, rows, groups, person)


__all__ = ["worker_entitlements"]
