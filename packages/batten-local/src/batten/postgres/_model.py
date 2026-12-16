"""Declarations shared by the connection source and the migration runner."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import LiteralString, cast

from psycopg import sql

SCHEMA = re.compile(r"[a-z][a-z0-9_]{0,40}")
RESERVED_SCHEMAS = frozenset({"app_data", "batten_guard", "public"})
TABLE = re.compile(r"[a-z][a-z0-9_]{0,62}")
PRIVILEGES = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})
APPEND_ONLY_PRIVILEGES = ("SELECT", "INSERT")
PLATFORM_TABLE = "store_platform_extensions"


class StoreUnavailable(Exception):
    """The store could not complete a call. Never carries native text. `ambiguous` is true
    only when the failure came while COMMIT was in flight, so the effect is unknown. `code`
    says why no connection could be made, when that is known."""

    def __init__(
        self, ambiguous: bool = False, code: str = "database_unavailable"
    ) -> None:
        super().__init__("store unavailable")
        self.ambiguous, self.code = ambiguous, code


@dataclass(frozen=True)
class Grant:
    table: str
    privileges: tuple[str, ...]  # to <schema>_runtime only


@dataclass(frozen=True)
class Migration:
    version: int
    statements: tuple[str, ...]  # placeholders {schema}, and {vector_schema} if needed
    grants: tuple[Grant, ...]
    additive: bool  # old code may run against this version
    append_only: tuple[str, ...] = ()  # tables that get the refuse-change triggers


@dataclass(frozen=True)
class Component:
    name: str
    migrations: tuple[Migration, ...]
    extensions: tuple[str, ...] = ()  # e.g. ("vector",)


def check_schema(schema: str) -> str:
    if (
        not SCHEMA.fullmatch(schema)
        or schema in RESERVED_SCHEMAS
        or schema.startswith(("pg_", "batten_guard"))
    ):
        raise ValueError("unsupported store schema")
    return schema


def check_component(component: Component) -> None:
    if not SCHEMA.fullmatch(component.name):
        raise ValueError("unsupported store component name")
    versions = [m.version for m in component.migrations]
    if versions != sorted(set(versions)) or any(v < 1 for v in versions):
        raise ValueError(f"store migrations out of order: {component.name}")
    for migration in component.migrations:
        for grant in migration.grants:
            if (
                not TABLE.fullmatch(grant.table)
                or not set(grant.privileges) <= PRIVILEGES
            ):
                raise ValueError(f"unsupported store grant: {component.name}")
            if grant.table in migration.append_only:
                raise ValueError(
                    f"append-only table is granted by the runner: {grant.table}"
                )
        if not all(TABLE.fullmatch(t) for t in migration.append_only):
            raise ValueError(f"unsupported append-only table: {component.name}")


def migration_digest(migration: Migration, component: Component) -> str:
    body = [
        list(migration.statements),
        [[g.table, list(g.privileges)] for g in migration.grants],
        list(migration.append_only),
        migration.additive,
        list(component.extensions),
    ]
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def runtime_role(schema: str) -> str:
    return f"{schema}_runtime"


def owner_role(schema: str) -> str:
    return f"{schema}_owner"


def raw(text: str) -> sql.SQL:
    """SQL assembled from validated names and a component's own statements, never from a
    caller's values."""
    return sql.SQL(cast("LiteralString", text))
