"""Fixtures for the PostgreSQL store family (integration tier only).

`pg_server` starts a native PostgreSQL 18 cluster through pgserver on a Unix socket, never
TCP. The roles it creates mirror the deployment: a login that runs store code, and a
non-superuser provisioner with `CREATEROLE` that runs `migrate`."""

from __future__ import annotations

import asyncio
import copy
import secrets
import sys
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psycopg
import pytest
import umf_codegen
from batten.postgres import ConnectionSource, SourceSettings, StoreFamily, migrate
from batten.postgres.permissions import LedgerKeys
from pgsupport import (
    LOGIN,
    PROVISIONER,
    SCHEMA,
    TEMPLATE,
    TEMPLATE_COMPONENTS,
    PgServer,
)
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict


@pytest.fixture(autouse=True)
def published_batten(monkeypatch: pytest.MonkeyPatch) -> None:
    """Preparation without wheels pins Batten's own from PyPI; tests use fabricated pins."""
    module = sys.modules.get("batten.hosting.databricks._install")
    if module is not None:
        monkeypatch.setattr(
            module,
            "published_wheels",
            lambda names: [
                f"{name}==0.1.0 --hash=sha256:{'0' * 64}" for name in sorted(names)
            ],
        )


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--signin-test-pg",
        default=None,
        help="Private PostgreSQL 18 Unix-socket conninfo for sign-in store conformance",
    )
    parser.addoption(
        "--workspace-config",
        default=None,
        help="JSON file written by scripts/workspace_stores.py for the workspace probes",
    )
    parser.addoption(
        "--require-lintel",
        action="store_true",
        help="Fail the approval install test when Lintel is missing",
    )
    parser.addoption(
        "--approval-runtime",
        default=None,
        help="Python for the installed approval desk, when not .cache/approval-runtime",
    )


@pytest.fixture(scope="session", autouse=True)
def compiled_once() -> Iterator[None]:
    """One answer per request to the pinned UMF compiler. Installing a model starts its program
    nine times, over a second each, and nearly every database here is made from the same model.
    A request that differs in anything, and one that was refused, still runs."""
    run, answers = umf_codegen.execute, dict[tuple[str, str], dict[str, object]]()

    def execute(
        request: dict[str, object], timeout_seconds: float, **options: Any
    ) -> dict[str, object]:
        key = (repr(options), repr(request))
        if key not in answers:
            answers[key] = run(request, timeout_seconds, **options)
        return copy.deepcopy(answers[key])

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(umf_codegen, "execute", execute)
        yield


@pytest.fixture(scope="session")
def pg_server() -> Iterator[PgServer]:
    from pgserver.postgres_server import get_server

    with tempfile.TemporaryDirectory(prefix="batten-pg-") as data:
        server = get_server(Path(data) / "pgdata", cleanup_mode="stop")
        try:
            base = server.get_uri()
            assert str(conninfo_to_dict(base).get("host", "")).startswith(
                "/"
            )  # Unix socket
            pg = PgServer(base)
            with psycopg.connect(pg.admin, autocommit=True) as admin:
                admin.execute(
                    sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER").format(
                        sql.Identifier(LOGIN)
                    )
                )
                admin.execute(
                    sql.SQL("CREATE ROLE {} LOGIN CREATEROLE NOSUPERUSER").format(
                        sql.Identifier(PROVISIONER)
                    )
                )
                admin.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEMPLATE))
                )
                admin.execute(
                    sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                        sql.Identifier(TEMPLATE), sql.Identifier(PROVISIONER)
                    )
                )
            with psycopg.connect(
                pg.conninfo("postgres", TEMPLATE), autocommit=True
            ) as t:
                t.execute("CREATE EXTENSION vector")
            # A thread of its own: a loop may already be running in the caller.
            with ThreadPoolExecutor(1) as pool:
                pool.submit(
                    asyncio.run,
                    migrate(
                        pg.conninfo(PROVISIONER, TEMPLATE),
                        SCHEMA,
                        [LOGIN],
                        TEMPLATE_COMPONENTS,
                    ),
                ).result()
            yield pg
        finally:
            server.cleanup()


@pytest.fixture
def new_database(pg_server: PgServer) -> Iterator[Callable[[bool], str]]:
    """Creates databases and drops them afterwards. `template=False` gives an empty one
    where the provisioner may create things."""
    made: list[str] = []

    def make(template: bool = True) -> str:
        name = f"t_{secrets.token_hex(6)}"
        extra = (
            sql.SQL(" TEMPLATE {}").format(sql.Identifier(TEMPLATE))
            if template
            else sql.SQL("")
        )
        pg_server.execute(
            sql.SQL("CREATE DATABASE {}{}").format(sql.Identifier(name), extra)
        )
        if not template:
            pg_server.execute(
                sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                    sql.Identifier(name), sql.Identifier(PROVISIONER)
                )
            )
        made.append(name)
        return name

    yield make
    for name in made:
        pg_server.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(name)
            )
        )


@pytest.fixture
def store_database(pg_server: PgServer, new_database: Callable[[bool], str]) -> str:
    """Runtime conninfo for a fresh database cloned from the migrated template."""
    return pg_server.conninfo(LOGIN, new_database(True))


@pytest.fixture
def ledger_keys() -> LedgerKeys:
    return LedgerKeys(secrets.token_bytes(32))


@pytest.fixture
async def store_source(store_database: str) -> AsyncIterator[ConnectionSource]:
    source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
    await source.prepare(TEMPLATE_COMPONENTS)
    yield source
    await source.aclose()


@pytest.fixture
async def store_family(store_source: ConnectionSource) -> StoreFamily:
    return StoreFamily(store_source, "test-app")


@pytest.fixture(autouse=True)
def host_process_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """A launcher or a host entry sets process-wide state once; no test leaves it for the next."""
    from batten.hosting.databricks import _platforms
    from batten.lakebase import _workspace

    monkeypatch.setattr(_platforms, "_STARTED", [])
    monkeypatch.setattr(_workspace, "_HOST", [])
