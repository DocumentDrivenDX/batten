"""The login-role sequence for Lakebase, checked statement by statement (no database)."""

from __future__ import annotations

from typing import Any, cast

from batten.umf_postgres.local.provision import create_login_role, grant_runtime
from psycopg import Connection


class Recorder:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement: Any, params: Any = None) -> None:
        text = statement if isinstance(statement, str) else statement.as_string()
        self.statements.append(text if params is None else f"{text} {params}")


def test_the_service_principal_becomes_a_role_in_the_tutorial_order() -> None:
    db = Recorder()
    create_login_role(cast(Connection[Any], db), "client-1", "databricks_postgres")
    assert db.statements == [
        "CREATE EXTENSION IF NOT EXISTS databricks_auth",
        "SELECT databricks_create_role(%s, 'SERVICE_PRINCIPAL') ('client-1',)",
        'GRANT CONNECT ON DATABASE "databricks_postgres" TO "client-1"',
    ]


def test_the_runtime_membership_does_not_inherit() -> None:
    """Only a release with entitlements needs the batch role."""
    db = Recorder()
    grant_runtime(cast(Connection[Any], db), "client-1")
    grant_runtime(cast(Connection[Any], db), "client-1", entitlements=True)
    plain, entitled = (
        '"batten_guard_runner"',
        '"batten_guard_runner", "batten_guard_batch"',
    )
    assert db.statements == [
        f'GRANT {roles} TO "client-1" WITH INHERIT FALSE, SET TRUE'
        for roles in (plain, entitled)
    ]
