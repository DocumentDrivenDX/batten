"""Names shared by the PostgreSQL store tests.

`pg_server` starts a native PostgreSQL 18 cluster through pgserver on a Unix socket, never
TCP. The roles it creates mirror the deployment: a login that runs store code, and a
non-superuser provisioner with `CREATEROLE` that runs `migrate`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import LiteralString, cast

import psycopg
from batten.postgres.audit import COMPONENT as AUDIT
from batten.postgres.identity import COMPONENT as IDENTITY
from batten.postgres.messaging import COMPONENT as MESSAGING
from batten.postgres.model import COMPONENT as MODEL
from batten.postgres.notify import COMPONENT as NOTIFY
from batten.postgres.permissions import COMPONENT as PERMISSIONS
from batten.postgres.platform import COMPONENT as PLATFORM
from batten.postgres.realtime import COMPONENT as REALTIME
from batten.postgres.services import COMPONENT as SERVICES
from batten.postgres.settings import COMPONENT as SETTINGS
from batten.postgres.transfers import COMPONENT as TRANSFERS
from batten.postgres.vector import COMPONENT as VECTOR
from psycopg import sql
from psycopg.conninfo import make_conninfo

SCHEMA = "batten_store"
LOGIN = "batten_store_login"
PROVISIONER = "batten_store_provisioner"
TEMPLATE = "batten_store_template"
COMPONENTS = (PERMISSIONS, MESSAGING, NOTIFY, REALTIME)
# Components whose extensions only a superuser may create: the template database gets the
# extension from the test cluster's superuser, as an operator would install it.
TEMPLATE_COMPONENTS = (
    *COMPONENTS,
    SERVICES,
    VECTOR,
    PLATFORM,
    SETTINGS,
    AUDIT,
    MODEL,
    TRANSFERS,
    IDENTITY,
)


def q(text: str) -> sql.SQL:
    """Test SQL built from fixed names."""
    return sql.SQL(cast("LiteralString", text))


@dataclass(frozen=True)
class PgServer:
    admin: str  # superuser conninfo to the maintenance database

    def conninfo(self, user: str, database: str) -> str:
        return make_conninfo(self.admin, user=user, dbname=database)

    def execute(
        self, statement: sql.SQL | sql.Composed, database: str = "postgres"
    ) -> None:
        with psycopg.connect(
            self.conninfo("postgres", database), autocommit=True
        ) as conn:
            conn.execute(statement)
