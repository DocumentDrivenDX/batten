from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any, cast

import psycopg
import pytest
from batten.hosting.databricks._audit_cli import remove_older
from pgsupport import LOGIN, PROVISIONER, SCHEMA, PgServer, q

pytestmark = pytest.mark.integration

WHO = "user:ana@example.com"
Pair = tuple[psycopg.Connection[Any], psycopg.Connection[Any]]
OLD, NEW = "now() - interval '400 days'", "now() - interval '10 days'"


def seed(owner: psycopg.Connection[Any], application: str, when: str, n: int) -> None:
    for i in range(n):
        owner.execute(
            q(
                f"INSERT INTO {SCHEMA}.audit_events"
                " (application, at, actor, operation, invocation, status, mutation, frame)"
                f" VALUES (%s, {when}, 'alex', 'submit', %s, 'succeeded', true, '{{}}')"
            ),
            (application, f"c-{when[:12]}-{i}"),
        )
    owner.commit()


def count(owner: psycopg.Connection[Any], application: str) -> int:
    row = owner.execute(
        q(f"SELECT count(*) FROM {SCHEMA}.audit_events WHERE application = %s"),
        (application,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def guarded(owner: psycopg.Connection[Any]) -> bool:
    row = owner.execute(
        "SELECT tgenabled FROM pg_trigger WHERE tgname = 'audit_events_refuse_row'"
    ).fetchone()
    return row is not None and row[0] == "O"


@pytest.fixture
def databases(
    pg_server: PgServer, new_database: Callable[[bool], str]
) -> Iterator[Pair]:
    name = new_database(True)
    with (
        psycopg.connect(pg_server.conninfo("postgres", name)) as admin,
        psycopg.connect(pg_server.conninfo(PROVISIONER, name)) as login,
    ):
        yield admin, login


def test_it_removes_older_rows_of_one_application_and_leaves_a_marker(
    databases: Pair,
) -> None:
    admin, login = databases
    seed(admin, "desk", OLD, 3)
    seed(admin, "desk", NEW, 2)
    seed(admin, "other", OLD, 4)
    done = remove_older(login, SCHEMA, "desk", 365, WHO)
    login.commit()
    assert done["removed"] == 3
    assert count(admin, "desk") == 2 + 1
    assert count(admin, "other") == 4
    marker = admin.execute(
        q(
            f"SELECT actor, status, mutation, at, frame FROM {SCHEMA}.audit_events"
            " WHERE application = 'desk' AND operation = 'audit-retention'"
        )
    ).fetchall()
    assert len(marker) == 1
    actor, status, mutation, at, frame = marker[0]
    assert (actor, status, mutation) == (WHO, "removed", True)
    attributes = frame["attributes"]
    assert attributes["removed"] == 3
    assert attributes["older_than_days"] == 365
    assert attributes["database_role"] == PROVISIONER
    assert done["recorded_at"] == at.isoformat()
    assert json.dumps(done)


def test_a_run_that_finds_nothing_still_leaves_its_marker(databases: Pair) -> None:
    admin, login = databases
    seed(admin, "desk", NEW, 2)
    done = remove_older(login, SCHEMA, "desk", 365, WHO)
    login.commit()
    assert done["removed"] == 0
    assert count(admin, "desk") == 3


def test_the_marker_survives_a_later_run_within_the_period(databases: Pair) -> None:
    admin, login = databases
    seed(admin, "desk", OLD, 1)
    remove_older(login, SCHEMA, "desk", 365, WHO)
    login.commit()
    again = remove_older(login, SCHEMA, "desk", 365, WHO)
    login.commit()
    assert again["removed"] == 0
    assert count(admin, "desk") == 2


def test_the_table_stays_append_only_afterwards(databases: Pair) -> None:
    admin, login = databases
    seed(admin, "desk", OLD, 1)
    remove_older(login, SCHEMA, "desk", 365, WHO)
    login.commit()
    assert guarded(admin)
    with pytest.raises(psycopg.errors.RestrictViolation):
        admin.execute(q(f"DELETE FROM {SCHEMA}.audit_events"))


def test_a_failure_removes_nothing_and_leaves_the_guard_on(databases: Pair) -> None:
    admin, login = databases
    seed(admin, "desk", OLD, 2)
    with pytest.raises(psycopg.Error):
        remove_older(login, SCHEMA, "desk", 365, cast("str", None))
    login.rollback()
    assert count(admin, "desk") == 2
    assert guarded(admin)


def test_the_running_hosts_login_cannot_lift_the_guard(
    pg_server: PgServer, new_database: Callable[[bool], str]
) -> None:
    name = new_database(True)
    with psycopg.connect(pg_server.conninfo(LOGIN, name)) as runtime:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            runtime.execute(
                q(
                    f"ALTER TABLE {SCHEMA}.audit_events"
                    " DISABLE TRIGGER audit_events_refuse_row"
                )
            )
        runtime.rollback()
        with pytest.raises(psycopg.Error):
            remove_older(runtime, SCHEMA, "desk", 1, WHO)
