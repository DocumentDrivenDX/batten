"""The first admission of each person on a shared table installation (SD-035 3.4): the row
and its audit record are written together, once."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import psycopg
import pytest
from batten.contracts import Actor
from batten.hosting.databricks._admission import AUDIT_UNAVAILABLE, FirstAdmissions
from batten.hosting.local.artifacts import LocalObservations
from batten.postgres import StoreFamily, StoreUnavailable
from batten.postgres.audit import PostgresAudit
from batten.postgres.identity import PostgresPeopleSeen
from pgsupport import SCHEMA, PgServer, q
from psycopg.conninfo import conninfo_to_dict

pytestmark = pytest.mark.integration
ANA = Actor("user:ana@example.org", session="11@456")
SUBJECT = "workspace-user:11"


async def unavailable(_frame: Mapping[str, object]) -> None:
    raise StoreUnavailable


def counts(store_database: str, pg_server: PgServer) -> tuple[int, int]:
    database = str(conninfo_to_dict(store_database)["dbname"])
    with psycopg.connect(pg_server.conninfo("postgres", database)) as admin:
        seen = admin.execute(q(f"SELECT count(*) FROM {SCHEMA}.people_seen")).fetchone()
        audit = admin.execute(
            q(
                f"SELECT count(*) FROM {SCHEMA}.audit_events"
                " WHERE operation = 'identity:first_admission'"
            )
        ).fetchone()
    assert seen is not None and audit is not None
    return seen[0], audit[0]


async def test_a_first_admission_is_written_with_its_record_once(
    store_family: StoreFamily, store_database: str, pg_server: PgServer, tmp_path: Path
) -> None:
    log = LocalObservations(tmp_path, "test-app", timeout_ms=1000)
    log.durable = PostgresAudit(store_family.source, "test-app").append
    seen = PostgresPeopleSeen(store_family.source, "test-app")
    try:
        first = FirstAdmissions(seen, log)
        assert await first.admit(ANA, SUBJECT, "group") is None
        assert await first.admit(ANA, SUBJECT, "group") is None
        assert counts(store_database, pg_server) == (1, 1)
        again = FirstAdmissions(seen, log)
        assert await again.admit(ANA, SUBJECT, "roster") is None
        assert counts(store_database, pg_server) == (1, 1)
    finally:
        await log.aclose()
    local = (tmp_path / "audit.jsonl").read_text()
    assert local.count("identity:first_admission") == 1
    assert '"subject":"workspace-user:11"' in local.replace(" ", "")
    assert '"path":"group"' in local.replace(" ", "")


async def test_a_record_that_fails_leaves_no_row_and_refuses(
    store_family: StoreFamily, store_database: str, pg_server: PgServer, tmp_path: Path
) -> None:
    log = LocalObservations(tmp_path, "test-app", timeout_ms=1000)
    log.durable = unavailable
    seen = PostgresPeopleSeen(store_family.source, "test-app")
    try:
        first = FirstAdmissions(seen, log)
        assert await first.admit(ANA, SUBJECT, "group") == AUDIT_UNAVAILABLE
        assert counts(store_database, pg_server) == (0, 0)
        log.durable = PostgresAudit(store_family.source, "test-app").append
        assert await first.admit(ANA, SUBJECT, "group") is None
        assert counts(store_database, pg_server) == (1, 1)
    finally:
        await log.aclose()


async def test_the_row_and_its_record_commit_together(
    store_family: StoreFamily, store_database: str, pg_server: PgServer
) -> None:
    """A failure after both writes, before the commit, keeps neither."""
    audit = PostgresAudit(store_family.source, "test-app")
    frame: dict[str, object] = {
        "actor": ANA.subject,
        "operation": "identity:first_admission",
        "invocation": "call-1",
        "status": "admitted",
        "mutation": False,
    }

    async def written_then_lost() -> None:
        await audit.append(frame)
        raise RuntimeError("lost before the commit")

    seen = PostgresPeopleSeen(store_family.source, "test-app")
    with pytest.raises(RuntimeError):
        await seen.first(SUBJECT, "group", written_then_lost)
    assert counts(store_database, pg_server) == (0, 0)


async def test_the_runtime_cannot_forget_a_person(
    store_family: StoreFamily, store_database: str
) -> None:
    async def nothing() -> None:
        return None

    seen = PostgresPeopleSeen(store_family.source, "test-app")
    assert await seen.first(SUBJECT, "roster", nothing)
    assert not await seen.first(SUBJECT, "roster", nothing)
    with (
        psycopg.connect(store_database) as db,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        db.execute(q(f"SET ROLE {SCHEMA}_runtime"))
        db.execute(q(f"DELETE FROM {SCHEMA}.people_seen"))
