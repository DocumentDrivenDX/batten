"""Graph data on a deployed host, stored by Truss in the application's own database.

The operator runs `provision_graph` once (an administrative step that installs Truss in the
`truss` schema beside Batten's store schema) and gives the host the binding built here. Truss
is one installation per database. On Lakebase (18.7) Truss 0.0.58 refuses the install (`third_party_grant`, `databricks_gateway`)
(`scripts/workspace_graph.py`, 2026-12-10) and neither step has completed there."""

from __future__ import annotations

from collections.abc import Callable

import psycopg
from batten.capabilities import GraphBindingConfig
from batten.graph import parse_graph
from batten.truss.graph import TrussGraphBackend
from batten.umf_postgres.local.hosted_worker import require_tls_dsn

from ._deployment import Deployment

SETTING = "graph_data"


def graph_binding(
    deployment: Deployment,
    dsn: str,
    *,
    password: Callable[[], str] | None = None,
    bun: str = "bun",
) -> GraphBindingConfig:
    """The graph binding for a release that declares `graph_data`: its declared types and
    properties become Truss's catalog, and each call connects with `dsn` (TLS required) and,
    when given, a fresh `password()` such as a short-lived Lakebase token."""
    settings = deployment.settings.get(SETTING)
    if settings is None:
        raise ValueError("deployment declares no graph data")
    spec = parse_graph(settings)
    target = require_tls_dsn(dsn)

    def connect() -> psycopg.Connection:
        if password is None:
            return psycopg.connect(target)
        return psycopg.connect(target, password=password())

    return GraphBindingConfig(TrussGraphBackend(spec, connect, bun=bun))
