"""The durable audit record: committed before `append` returns, and never changed after."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.contracts import Actor
from batten.hosting.local.artifacts import LocalObservations
from batten.postgres import StoreFamily, StoreUnavailable
from batten.postgres.audit import PostgresAudit
from pgsupport import SCHEMA, PgServer, q
from psycopg.conninfo import conninfo_to_dict

pytestmark = pytest.mark.integration


def frame(status: str, **more: object) -> dict[str, object]:
    return {
        "actor": "alex",
        "operation": "submit",
        "invocation": "call-1",
        "status": status,
        "mutation": True,
        **more,
    }


async def unavailable(_frame: Mapping[str, object]) -> None:
    raise StoreUnavailable


async def rows(family: StoreFamily, application: str) -> list[tuple[Any, ...]]:
    async def work(cur: Any) -> list[tuple[Any, ...]]:
        await cur.execute(
            q(
                f"SELECT actor, operation, invocation, status, mutation, frame"
                f" FROM {SCHEMA}.audit_events WHERE application = %s ORDER BY seq"
            ),
            (application,),
        )
        return await cur.fetchall()

    return await family.source.run(work)


async def test_frames_are_kept_in_order_for_one_application(
    store_family: StoreFamily,
) -> None:
    audit = PostgresAudit(store_family.source, "test-app")
    await audit.append(frame("started"))
    await audit.append(frame("succeeded", code="fabricated", attributes={"n": 1}))
    await PostgresAudit(store_family.source, "other-app").append(frame("denied"))
    found = await rows(store_family, "test-app")
    assert [r[:5] for r in found] == [
        ("alex", "submit", "call-1", "started", True),
        ("alex", "submit", "call-1", "succeeded", True),
    ]
    assert found[1][5]["attributes"] == {"n": 1}


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE {s}.audit_events SET status = 'ok'",
        "DELETE FROM {s}.audit_events",
        "TRUNCATE {s}.audit_events",
    ],
)
async def test_the_running_host_cannot_change_or_remove_a_row(
    store_family: StoreFamily, statement: str
) -> None:
    await PostgresAudit(store_family.source, "test-app").append(frame("started"))

    async def work(cur: Any) -> None:
        await cur.execute(q(statement.format(s=SCHEMA)))

    with pytest.raises(StoreUnavailable):  # insufficient privilege
        await store_family.source.run(work)
    assert len(await rows(store_family, "test-app")) == 1


async def test_even_the_owner_or_a_superuser_is_stopped_by_the_trigger(
    store_family: StoreFamily, pg_server: PgServer, store_database: str
) -> None:
    await PostgresAudit(store_family.source, "test-app").append(frame("started"))
    database = conninfo_to_dict(store_database)["dbname"]
    with (
        psycopg.connect(pg_server.conninfo("postgres", str(database))) as admin,
        pytest.raises(psycopg.errors.RestrictViolation),
    ):
        admin.execute(q(f"DELETE FROM {SCHEMA}.audit_events"))


async def test_a_frame_the_database_does_not_take_is_not_captured(
    store_family: StoreFamily, tmp_path: Path
) -> None:
    log = LocalObservations(tmp_path, "test-app", timeout_ms=1000)
    log.durable = PostgresAudit(store_family.source, "test-app").append
    actor = Actor("alex")
    try:
        await log.capture(actor, "submit", "call-1", "started", True)
        log.durable = unavailable
        with pytest.raises(RuntimeError, match="durable capture unavailable"):
            await log.capture(actor, "submit", "call-2", "started", True)
    finally:
        await log.aclose()
    local = (tmp_path / "audit.jsonl").read_text()
    assert "call-1" in local and "call-2" not in local
