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
