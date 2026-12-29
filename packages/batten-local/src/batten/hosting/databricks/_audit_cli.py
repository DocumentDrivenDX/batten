from __future__ import annotations

import json
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
from batten.hosting.local.artifacts import ArgumentParser
from batten.permissions import principal_problem
from batten.umf_postgres.hosted import DatabaseUnreachable
from psycopg import sql

from ._deployment import Deployment
from ._installation import operator_session
from ._relational import provisioning_connection

TABLE = "audit_events"
GUARD = "audit_events_refuse_row"
OPERATION = "audit-retention"
OWNER = (
    "SELECT pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n"
    " ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s"
)
CUTOFF = "SELECT clock_timestamp() - make_interval(days => %s)"
REMOVE = (
    "WITH gone AS (DELETE FROM {table} WHERE application = %s AND at < %s RETURNING 1)"
    " SELECT count(*) FROM gone"
)
MARKER = (
    "INSERT INTO {table} (application, actor, operation, invocation, status, mutation, frame)"
    " VALUES (%s, %s, %s, %s, 'removed', true, %s::jsonb) RETURNING at"
)


def remove_older(
    db: Any, schema: str, application: str, days: int, operator: str
) -> dict[str, object]:
    table = sql.Identifier(schema, TABLE)
    found = db.execute(OWNER, (schema, TABLE)).fetchone()
    if found is None:
        raise ValueError(
            f"no {TABLE} in schema {schema}: the stores binding lacks audit"
        )
    (holder,) = found
    (login,) = db.execute("SELECT current_user").fetchone()
    if holder != login:
        db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(holder)))
    (cutoff,) = db.execute(CUTOFF, (days,)).fetchone()
    (user,) = db.execute("SELECT session_user").fetchone()
    db.execute(
        sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(
            table, sql.Identifier(GUARD)
        )
    )
    (removed,) = db.execute(
        sql.SQL(REMOVE).format(table=table), (application, cutoff)
    ).fetchone()
    db.execute(
        sql.SQL("ALTER TABLE {} ENABLE TRIGGER {}").format(table, sql.Identifier(GUARD))
    )
    frame: dict[str, object] = {
        "actor": operator,
        "operation": OPERATION,
        "invocation": f"retention-{uuid.uuid4()}",
        "status": "removed",
        "mutation": True,
        "attributes": {
            "application": application,
            "database_role": user,
            "older_than_days": days,
            "cutoff": cutoff.isoformat(),
            "removed": removed,
        },
    }
    (at,) = db.execute(
        sql.SQL(MARKER).format(table=table),
        (
            application,
            operator,
            OPERATION,
            frame["invocation"],
            json.dumps(frame, separators=(",", ":")),
        ),
    ).fetchone()
    return {
        "application": application,
        "removed": removed,
        "cutoff": cutoff.isoformat(),
        "recorded_at": at.isoformat(),
        "operator": operator,
    }


def audit_retention_command(
    argv: list[str], admit: Callable[[Path, Path], Deployment]
) -> int:
    parser = ArgumentParser(prog="batten-databricks audit-retention")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--as", dest="operator", required=True, metavar="PRINCIPAL")
    parser.add_argument("--older-than-days", type=int, required=True, metavar="DAYS")
    args = parser.parse_args(argv)
    try:
        if principal_problem(args.operator) is not None:
            raise ValueError("--as must name a person, such as user:ana@example.com")
        if args.older_than_days < 1:
            raise ValueError("--older-than-days must be at least 1")
        session = operator_session(
            args.bundle,
            args.deployment,
            admit,
            lambda admitted: provisioning_connection(admitted.data),
        )
        plan = session.admitted.stores
        if plan is None or "audit" not in plan.components:
            raise ValueError("the stores binding does not list audit")
        with session.connection.connect() as db:
            done = remove_older(
                db,
                plan.schema,
                session.admitted.artifact.id,
                args.older_than_days,
                args.operator,
            )
        print(json.dumps(done, sort_keys=True))
        return 0
    except psycopg.Error as error:
        said = (
            error.code
            if isinstance(error, DatabaseUnreachable)
            else type(error).__name__
        )
        print(f"audit-retention refused: {said}", file=sys.stderr)
        return 2
    except (KeyError, OSError, ValueError) as error:
        print(f"audit-retention refused: {error}", file=sys.stderr)
        return 2
