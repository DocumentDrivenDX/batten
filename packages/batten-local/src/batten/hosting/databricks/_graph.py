"""Graph data on a deployed host, stored by Truss in the application's own database.

The operator runs `provision_graph` once (an administrative step that installs Truss in the
`truss` schema beside Batten's store schema) and gives the host the binding built here. Truss
is one installation per database. On Lakebase the install needs
`provision_graph(tolerate_lakebase_platform_grantees=True)`, an explicit opt-in whose trade-off is
in the graph guide; with it, provisioning, the operations and this binding ran there as a
non-owner role (`scripts/workspace_graph.py`, 2026-12-10). A deployed host serving a graph has not."""

from __future__ import annotations

from collections.abc import Callable

import psycopg
from batten.capabilities import GraphBindingConfig
from batten.graph import parse_graph
from batten.truss.graph import TrussGraphBackend
from batten.umf_postgres.hosted import connect_once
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
            return connect_once(target)
        return connect_once(target, password=password())

    return GraphBindingConfig(TrussGraphBackend(spec, connect, bun=bun))
