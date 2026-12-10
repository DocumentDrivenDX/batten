"""Stores for the graph contract tests: each test runs on every store."""

from __future__ import annotations

import secrets
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest
from batten.graph.sqlite import SqliteGraphStore
from psycopg import sql


def truss_store(request: pytest.FixtureRequest) -> Iterator[Callable]:
    """Builds a Truss-backed store for a graph spec, each on a database of its own."""
    pytest.importorskip("truss.graph")
    from batten.truss.graph import GraphRoles, TrussGraphBackend, provision_graph
    from pgsupport import LOGIN

    server = request.getfixturevalue("pg_server")
    database = request.getfixturevalue("new_database")(False)
    token = secrets.token_hex(4)
    roles = GraphRoles(f"gr_{token}", f"gw_{token}")

    def make(spec):
        def admin():
            return psycopg.connect(server.conninfo("postgres", database))

        def login():
            return psycopg.connect(server.conninfo(LOGIN, database))

        # A thread of its own: Truss runs a JavaScript engine that refuses a running loop.
        with ThreadPoolExecutor(1) as pool:
            pool.submit(
                provision_graph,
                spec,
                admin=admin,
                login=login,
                login_role=LOGIN,
                roles=roles,
            ).result()
        return TrussGraphBackend(spec, login)

    yield make
    with psycopg.connect(server.conninfo("postgres", database), autocommit=True) as db:
        candidates = {roles.reader, roles.writer} | {
            r[0]
            for r in db.execute(
                "SELECT rolname FROM pg_roles WHERE rolname LIKE 'truss\\_%'"
            )
        }
        # provision_graph may have failed before creating roles.reader/roles.writer;
        # only drop roles that actually exist.
        names = [
            r[0]
            for r in db.execute(
                "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
                [list(candidates)],
            )
        ]
        for role in names:
            db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
    for role in names:
        server.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


@pytest.fixture(params=["sqlite", pytest.param("truss", marks=pytest.mark.integration)])
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Callable]:
    """The Truss store needs `umf-truss`, Bun and a native PostgreSQL; the test is skipped
    where `umf-truss` is not installed."""
    if request.param == "sqlite":
        yield lambda spec: SqliteGraphStore(tmp_path / "graph.sqlite3")
        return
    yield from truss_store(request)


@pytest.fixture
def truss(request: pytest.FixtureRequest) -> Iterator[Callable]:
    yield from truss_store(request)
