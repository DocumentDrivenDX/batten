"""Graph data on the deployed Databricks host, behind the permission ledger.

The store here is SQLite: the Truss store has its own contract tests (`tests/graph`) and runs
on a native PostgreSQL. Nothing here ran against a Databricks workspace or Lakebase."""

from __future__ import annotations

from pathlib import Path

import pytest
from batten.capabilities import GraphBindingConfig
from batten.capabilities.compose import LateGate
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.graph import GraphError, PutNode, graph
from batten.graph.sqlite import SqliteGraphStore
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    NoCredentials,
    compose_capabilities,
)
from batten.hosting.databricks._graph import graph_binding
from batten.permissions import PermissionsError
from test_databricks_capabilities import DurableStore, Provider, approve, deploy
from test_databricks_jobs_deployment import Log

SETTINGS = {
    "hooks": [],
    "graph_data": {
        "graph": "work",
        "node_types": {"task": {"title": "string"}},
    },
}


class Live:
    """The running host, as far as the gate asks: every scope is live."""

    def scope_active(self, scope: ExecutionScope) -> bool:
        return True


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


def test_a_release_may_declare_graph_data(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, SETTINGS)
    assert deployment.composed
    assert deployment.settings == {"graph_data": SETTINGS["graph_data"]}


async def test_graph_is_admitted_only_with_a_binding_and_an_approved_request(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, SETTINGS)
    store = DurableStore()
    gate = LateGate()
    gate.bind(Live())
    args = (NoCredentials(), Log(), Provider(), gate)
    bound = DatabricksBindings(
        store, graph=GraphBindingConfig(SqliteGraphStore(tmp_path / "graph.sqlite3"))
    )
    with pytest.raises(PermissionsError, match="permission_pending"):
        await compose_capabilities(deployment, bound, *args)
    await approve(store, deployment)
    with pytest.raises(GraphError, match="capability_unavailable"):
        await compose_capabilities(deployment, DatabricksBindings(store), *args)
    built = await compose_capabilities(deployment, bound, *args)
    scope = ExecutionScope(
        ArtifactRef(deployment.artifact.id, deployment.artifact.digest),
        Actor("alex"),
        "req-1",
        10**9,
        "l",
    )
    g = graph(built.capabilities.context(scope))
    receipt = await g.apply([PutNode("task", "a", {"title": "x"})], request_id="r")
    assert [r.outcome for r in receipt.results] == ["created"]


def test_the_graph_binding_needs_a_declaration_and_a_tls_connection(
    tmp_path: Path,
) -> None:
    undeclared = deploy(tmp_path)
    with pytest.raises(ValueError, match="no graph data"):
        graph_binding(undeclared, "postgresql://u@h/db?sslmode=verify-full")
    (tmp_path / "again").mkdir()
    declared = deploy(tmp_path / "again", SETTINGS)
    with pytest.raises(ValueError):
        graph_binding(declared, "postgresql://u@h/db?sslmode=require")
    assert graph_binding(declared, "postgresql://u@h/db?sslmode=verify-full").backend
