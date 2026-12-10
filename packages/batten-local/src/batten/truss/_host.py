"""Opening Truss: the import, a transaction on a connection, and the assembly."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from batten.graph import (
    GraphError,
    GraphSpec,
)

from ._catalog import catalog_document

TIMEOUT_MS = 10_000
Connect = Callable[[], Any]  # a new psycopg connection, as the login named


def _truss() -> tuple[Any, Any, Any]:
    """`truss`, `truss.graph` and `truss.contracts`, typed `Any`: the dependency is optional,
    and an unresolved import is allowed for it in the type checker's settings."""
    try:
        import truss
        from truss import contracts, graph
    except ImportError:
        raise ImportError(
            "the Truss graph provider needs umf-truss (the `umf-truss` extra)"
        ) from None
    return truss, graph, contracts


def _open(connect: Connect) -> Any:
    connection = connect()
    connection.autocommit = True
    connection.execute(f"SET statement_timeout = {TIMEOUT_MS}")
    # Truss refuses an install where TimeZone is not UTC (or America/New_York); a cluster
    # may default to Etc/UTC, as on the CI runner.
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute("BEGIN")
    return connection


def _assembly(connection: Any) -> tuple[Any, Any, Any]:
    truss, _, _ = _truss()
    host = truss.adopt_psycopg_host(
        connection, statement_timeout_ms=TIMEOUT_MS, operation_timeout_ms=30_000
    )
    adopted = host.adopt_transaction()
    created = truss.create_reference_assembly(truss.CatalogRuntimeConfiguration(), host)
    if not hasattr(adopted, "value") or not hasattr(created, "value"):
        raise GraphError("unavailable", "truss host")
    return host, created.value, adopted.value


def _unwrap(result: Any, what: str) -> Any:
    if hasattr(result, "value"):
        return result.value
    raise GraphError("unavailable", what)


def _prepare(assembly: Any, spec: GraphSpec, bun: str) -> Any:
    truss, _, _ = _truss()
    document = truss.CatalogDocument(
        spec.graph, "r1", json.dumps(catalog_document(spec)).encode()
    )
    return assembly.prepare_catalog(
        (document,), source_version="0.10.0", bun_executable=bun
    )
