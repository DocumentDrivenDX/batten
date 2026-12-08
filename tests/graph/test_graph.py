from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from batten.capabilities import GraphBindingConfig, HostCapabilities
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.graph import (
    DeleteEdge,
    DeleteNode,
    GraphError,
    PutEdge,
    PutNode,
    graph,
    parse_graph,
)
from batten.graph.sqlite import SqliteGraphStore

GRAPH: dict[str, Any] = {
    "graph": "work",
    "node_types": ["person", "task"],
    "edge_types": ["assigned"],
    "history": True,
    "properties": {
        "person": {"name": "string"},
        "task": {"title": "string", "points": "integer"},
        "assigned": {"since": "string"},
    },
}
SETTINGS = {"graph_data": GRAPH}


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status, mutation))


def build(make: Callable, settings=SETTINGS):
    gate, capture = Gate(), Capture()
    store = make(parse_graph(settings["graph_data"]))
    caps = HostCapabilities(gate, capture, settings, graph=GraphBindingConfig(store))
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("alex"), "req-1", 10**9, "l")
    return caps.context(scope), gate, capture, store


def must(node):
    assert node is not None
    return node


SEED = [
    PutNode("sam", "person", {"name": "Sam"}, expect=0),
    PutNode("t1", "task", {"title": "Ship", "points": 3}, expect=0),
    PutEdge("e1", "assigned", "t1", "sam", {"since": "mon"}),
]


async def test_apply_get_and_exact_edge_reads(backend):
    ctx, _, capture, _ = build(backend)
    g = graph(ctx)
    receipt = await g.apply(SEED, receipt_key="seed")
    assert receipt.revision > 0 and receipt.changes == 3
    node = await g.get_node("t1")
    assert node is not None and node.properties == {"title": "Ship", "points": 3}
    assert node.version == 1
    (edge,) = await g.neighbors("sam", direction="in", edge_type="assigned")
    assert (edge.source, edge.target) == ("t1", "sam")
    assert await g.neighbors("sam", direction="out") == []
    assert len(await g.neighbors("t1")) == 1
    assert ("alex", "graph:apply", "ok", True) in capture.frames
    assert "Ship" not in repr(capture.frames)


async def test_repeated_receipt_key_returns_the_original_and_changed_content_is_refused(
    backend,
):
    g = graph(build(backend)[0])
    first = await g.apply(SEED, receipt_key="seed")
    assert await g.apply(SEED, receipt_key="seed") == first
    assert must(await g.get_node("sam")).version == 1  # not re-applied
    with pytest.raises(GraphError, match="precondition_failed"):
        await g.apply([PutNode("sam", "person", {"name": "Other"})], receipt_key="seed")


async def test_preconditions_and_atomicity(backend):
    g = graph(build(backend)[0])
    await g.apply(SEED, receipt_key="seed")
    with pytest.raises(GraphError, match="precondition_failed"):  # exists
        await g.apply([PutNode("sam", "person", {}, expect=0)], receipt_key="a")
    with pytest.raises(GraphError, match="precondition_failed"):  # stale version
        await g.apply([PutNode("sam", "person", {}, expect=5)], receipt_key="b")
    with pytest.raises(GraphError, match="precondition_failed"):  # missing endpoint
        await g.apply([PutEdge("e2", "assigned", "t1", "ghost")], receipt_key="c")
    with pytest.raises(GraphError, match="precondition_failed"):  # node has an edge
        await g.apply([DeleteNode("sam")], receipt_key="d")
    # a failing change rolls back the ones before it, and its key stays unused
    with pytest.raises(GraphError):
        await g.apply(
            [PutNode("t2", "task", {}), PutNode("sam", "person", {}, expect=9)],
            receipt_key="e",
        )
    assert await g.get_node("t2") is None
    await g.apply([PutNode("t2", "task", {})], receipt_key="e")
    await g.apply(
        [DeleteEdge("e1", expect=1), DeleteNode("sam", expect=1)], receipt_key="f"
    )
    assert await g.get_node("sam") is None and await g.neighbors("t1") == []
    updated = await g.apply(
        [PutNode("t1", "task", {"title": "Done"}, expect=1)], receipt_key="g"
    )
    assert must(await g.get_node("t1")).version == 2 and updated.revision > 1


async def test_types_and_values_are_checked_before_storage(backend):
    g = graph(build(backend)[0])
    with pytest.raises(GraphError, match="unknown_type"):
        await g.apply([PutNode("x", "robot")], receipt_key="a")
    with pytest.raises(GraphError, match="unknown_type"):
        await g.neighbors("sam", edge_type="blocks")
    for bad in ({"a": {"nested": 1}}, {"A": 1}, {"a": [object()]}, {"a": float("nan")}):
        with pytest.raises(GraphError, match="invalid_value"):
            await g.apply([PutNode("x", "task", bad)], receipt_key="b")
    for call in (
        g.apply([], receipt_key="c"),
        g.apply(SEED, receipt_key="bad key"),
        g.get_node("a b"),
        g.neighbors("sam", direction="sideways"),
        g.neighbors("sam", limit=0),
    ):
        with pytest.raises(GraphError, match="invalid_request"):
            await call
    assert await g.get_node("x") is None


async def test_history_and_change_feed_are_committed_and_whole_commits(backend):
    g = graph(build(backend)[0])
    await g.apply(SEED, receipt_key="seed")
    await g.apply(
        [PutNode("t1", "task", {"title": "Done"}, expect=1)], receipt_key="two"
    )
    revisions = await g.history("node:t1")
    assert [(r.version, r.operation, r.actor) for r in revisions] == [
        (2, "put", "alex"),
        (1, "put", "alex"),
    ]
    assert revisions[0].properties == {"title": "Done"}
    first = await g.feed(0, 1)
    assert len({r.revision for r in first}) == 1 and len(first) == 3
    rest = await g.feed(first[0].revision, 10)
    assert len(rest) == 1 and rest[0].revision > first[0].revision
    assert await g.feed(rest[0].revision) == []


async def test_history_needs_declaration_and_scope_must_be_live(backend):
    settings = {
        "graph_data": {
            "graph": "work",
            "node_types": ["task"],
            "properties": {"task": {}},
        }
    }
    ctx, gate, capture, _ = build(backend, settings)
    g = graph(ctx)
    with pytest.raises(GraphError, match="capability_unavailable"):
        await g.history("node:x")
    await g.apply([PutNode("a", "task", {})], receipt_key="a")
    assert await g.get_node("a") is not None
    gate.live = False
    with pytest.raises(GraphError, match="permission_denied"):
        await g.get_node("a")
    assert capture.frames[-1][2] == "permission_denied"


async def test_sqlite_store_is_durable_across_instances(tmp_path):
    g = graph(build(lambda spec: SqliteGraphStore(tmp_path / "graph.sqlite3"))[0])
    await g.apply(SEED, receipt_key="seed")
    again = SqliteGraphStore(tmp_path / "graph.sqlite3")
    assert must(await again.get_node("sam")).properties == {"name": "Sam"}
    receipt = await again.apply(SEED, "seed", "x", datetime.now(UTC), True)
    assert receipt.revision == 1


def test_declaration_and_admission():
    with pytest.raises(GraphError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS)
    for bad in (
        {},
        {"graph": "Bad"},
        {"graph": "g", "x": 1},
        {"graph": "g", "history": 1},
        {"graph": "g", "node_types": ["a", "a"]},
    ):
        with pytest.raises(GraphError, match="invalid_request"):
            parse_graph(bad)


async def test_declared_properties_are_enforced_for_every_store(backend):
    g = graph(build(backend)[0])
    for bad in ({"colour": "red"}, {"title": 3}, {"points": "3"}, {"points": True}):
        with pytest.raises(GraphError, match="invalid_value"):
            await g.apply([PutNode("x", "task", bad)], receipt_key="a")
    await g.apply(
        [PutNode("x", "task", {"title": "ok", "points": None})], receipt_key="a"
    )
    stored = must(await g.get_node("x")).properties
    assert stored["title"] == "ok" and stored.get("points") is None


async def test_a_node_keeps_its_type(backend):
    g = graph(build(backend)[0])
    await g.apply(SEED, receipt_key="seed")
    with pytest.raises(GraphError, match="precondition_failed"):
        await g.apply([PutNode("sam", "task", {})], receipt_key="a")


async def test_neighbors_are_in_id_order_across_edge_types(backend):
    settings = {"graph_data": {**GRAPH, "edge_types": ["assigned", "blocks"]}}
    settings["graph_data"]["properties"] = {**GRAPH["properties"], "blocks": {}}
    g = graph(build(backend, settings)[0])
    await g.apply(
        [
            *SEED,
            PutNode("t2", "task", {}),
            PutEdge("a", "blocks", "t1", "t2"),
            PutEdge("z", "assigned", "t2", "sam"),
        ],
        receipt_key="seed",
    )
    assert [e.id for e in await g.neighbors("t2")] == ["a", "z"]
    assert [e.id for e in await g.neighbors("t2", limit=1)] == ["a"]
    assert [e.id for e in await g.neighbors("t2", direction="out")] == ["z"]
    assert [e.id for e in await g.neighbors("sam", edge_type="assigned")] == ["e1", "z"]
