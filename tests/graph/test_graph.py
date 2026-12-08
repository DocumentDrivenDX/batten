"""The graph contract (CONTRACT-018), on every store: SQLite, and Truss where installed."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from batten.capabilities import GraphBindingConfig, HostCapabilities
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.graph import (
    ABSENT,
    DeleteEdge,
    DeleteNode,
    GraphError,
    PutEdge,
    PutNode,
    Ref,
    at_version,
    graph,
    parse_graph,
)
from batten.graph.sqlite import SqliteGraphStore

GRAPH: dict[str, Any] = {
    "graph": "work",
    "node_types": {
        "person": {"name": "string"},
        "task": {"title": "string", "points": "integer"},
    },
    "edge_types": {
        "assigned": {
            "source": ["task"],
            "target": ["person"],
            "properties": {"since": "string"},
        },
        "blocks": {"source": ["task"], "target": ["task"]},
    },
    "history": True,
}
SETTINGS = {"graph_data": GRAPH}
SAM, T1, T2 = Ref("person", "sam"), Ref("task", "t1"), Ref("task", "t2")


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
    PutNode("person", "sam", {"name": "Sam"}, ABSENT),
    PutNode("task", "t1", {"title": "Ship", "points": 3}, ABSENT),
    PutEdge("assigned", "e1", T1, SAM, {"since": "mon"}),
]


async def test_apply_get_and_edge_reads(backend):
    ctx, _, capture, _ = build(backend)
    g = graph(ctx)
    receipt = await g.apply(SEED, request_id="seed")
    assert [(r.ref, r.outcome, r.version) for r in receipt.results] == [
        (SAM, "created", 1),
        (T1, "created", 1),
        (Ref("assigned", "e1"), "created", 1),
    ]
    assert not receipt.replayed and receipt.revision
    node = must(await g.get_node("task", "t1"))
    assert node.properties == {"title": "Ship", "points": 3} and node.version == 1
    edge = must(await g.get_edge("assigned", "e1"))
    assert (edge.source, edge.target, edge.properties) == (T1, SAM, {"since": "mon"})
    page = await g.neighbors(SAM, direction="in", edge_type="assigned")
    assert [e.id for e in page.edges] == ["e1"] and page.continuation is None
    assert (await g.neighbors(SAM, direction="out")).edges == ()
    assert len((await g.neighbors(T1)).edges) == 1
    assert await g.get_node("task", "nobody") is None
    assert ("alex", "graph:apply", "ok", True) in capture.frames
    assert "Ship" not in repr(capture.frames)


async def test_a_repeated_request_id_replays_and_changed_content_is_refused(backend):
    g = graph(build(backend)[0])
    first = await g.apply(SEED, request_id="seed")
    again = await g.apply(SEED, request_id="seed")
    assert again.replayed and again.results == first.results
    assert again.revision == first.revision
    assert must(await g.get_node("person", "sam")).version == 1  # not re-applied
    with pytest.raises(GraphError, match="precondition_failed") as refused:
        await g.apply([PutNode("person", "sam", {"name": "Other"})], request_id="seed")
    assert refused.value.detail == "request_conflict"


async def test_preconditions_and_atomicity(backend):
    g = graph(build(backend)[0])
    await g.apply(SEED, request_id="seed")

    async def refused(changes, detail, key):
        with pytest.raises(GraphError, match="precondition_failed") as caught:
            await g.apply(changes, request_id=key)
        assert caught.value.detail == detail

    await refused([PutNode("person", "sam", {}, ABSENT)], "key_exists", "a")
    await refused([PutNode("person", "sam", {}, at_version(5))], "version", "b")
    await refused([PutNode("person", "kim", {}, at_version(1))], "not_found", "c")
    await refused(
        [PutEdge("assigned", "e2", T1, Ref("person", "ghost"))], "endpoint", "d"
    )
    await refused([DeleteNode("person", "sam")], "has_edges", "e")
    await refused([DeleteNode("task", "nobody")], "not_found", "f")
    # a failing change rolls back the ones before it, and its request id stays unused
    await refused(
        [PutNode("task", "t2", {}), PutNode("person", "sam", {}, at_version(9))],
        "version",
        "g",
    )
    assert await g.get_node("task", "t2") is None
    await g.apply([PutNode("task", "t2", {})], request_id="g")
    await g.apply(
        [DeleteEdge("assigned", "e1", at_version(1)), DeleteNode("person", "sam")],
        request_id="h",
    )
    assert await g.get_node("person", "sam") is None
    assert (await g.neighbors(T1)).edges == ()
    done = await g.apply(
        [PutNode("task", "t1", {"title": "Done"}, at_version(1))], request_id="i"
    )
    assert [(r.outcome, r.version) for r in done.results] == [("changed", 2)]
    assert must(await g.get_node("task", "t1")).properties == {"title": "Done"}


async def test_an_unchanged_put_writes_nothing(backend):
    g = graph(build(backend)[0])
    await g.apply(SEED, request_id="seed")
    again = await g.apply([PutNode("person", "sam", {"name": "Sam"})], request_id="b")
    assert [(r.outcome, r.version) for r in again.results] == [("unchanged", 1)]
    assert again.revision == ""  # nothing was committed
    same = [PutEdge("assigned", "e1", T1, SAM, {"since": "mon"})]
    assert (await g.apply(same, request_id="c")).results[0].outcome == "unchanged"
    assert len((await g.history("person", "sam")).revisions) == 1


async def test_types_values_and_endpoints_are_checked_before_storage(backend):
    g = graph(build(backend)[0])
    with pytest.raises(GraphError, match="unknown_type"):
        await g.apply([PutNode("robot", "x")], request_id="a")
    with pytest.raises(GraphError, match="unknown_type"):
        await g.neighbors(SAM, edge_type="likes")
    with pytest.raises(GraphError, match="unknown_type"):
        await g.get_node("assigned", "e1")  # an edge type is not a node type
    for bad in ({"colour": "red"}, {"title": 3}, {"points": "3"}, {"points": True}):
        with pytest.raises(GraphError, match="invalid_value"):
            await g.apply([PutNode("task", "x", bad)], request_id="b")
    with pytest.raises(GraphError, match="precondition_failed") as wrong:
        await g.apply([PutEdge("assigned", "e", SAM, T1)], request_id="c")
    assert wrong.value.detail == "endpoint"  # assigned runs from a task to a person
    for call in (
        g.apply([], request_id="d"),
        g.apply(SEED, request_id="bad key"),
        g.get_node("task", "a b"),
        g.neighbors(SAM, direction="sideways"),
        g.neighbors(SAM, limit=0),
        g.apply([PutNode("task", "x", {}, at_version(0))], request_id="e"),
    ):
        with pytest.raises(GraphError, match="invalid_request"):
            await call
    await g.apply(
        [PutNode("task", "x", {"title": "ok", "points": None})], request_id="f"
    )
    stored = must(await g.get_node("task", "x")).properties
    assert stored["title"] == "ok" and stored.get("points") is None


async def test_ids_are_per_type_and_a_type_is_declared_once(backend):
    g = graph(build(backend)[0])
    await g.apply(
        [PutNode("person", "x", {}), PutNode("task", "x", {})], request_id="a"
    )
    assert must(await g.get_node("person", "x")).type == "person"
    assert must(await g.get_node("task", "x")).type == "task"
    for bad in (
        {
            "graph": "g",
            "node_types": {"a": {}},
            "edge_types": {"a": {"source": ["a"], "target": ["a"]}},
        },
        {"graph": "g", "node_types": {"a": {}}, "edge_types": {"e": {"source": ["a"]}}},
        {
            "graph": "g",
            "node_types": {"a": {}},
            "edge_types": {"e": {"source": ["b"], "target": ["a"]}},
        },
        {"graph": "g", "node_types": {"a": {"id": "string"}}},
        {"graph": "g", "node_types": {"a": {"p": "float"}}},
    ):
        with pytest.raises(GraphError, match="invalid_request"):
            parse_graph(bad)


async def test_neighbors_are_ordered_by_type_then_id_and_paged(backend):
    g = graph(build(backend)[0])
    await g.apply(
        [
            *SEED,
            PutNode("task", "t2", {}),
            PutEdge("blocks", "a", T1, T2),
            PutEdge("assigned", "z", T2, SAM),
            PutEdge("assigned", "b", T2, SAM),
        ],
        request_id="seed",
    )
    every = [(e.type, e.id) for e in (await g.neighbors(T2)).edges]
    assert every == [("assigned", "b"), ("assigned", "z"), ("blocks", "a")]
    seen, after = [], None
    while True:
        page = await g.neighbors(T2, limit=1, after=after)
        seen += [(e.type, e.id) for e in page.edges]
        after = page.continuation
        if after is None:
            break
    assert seen == every
    out = await g.neighbors(T2, direction="out")
    assert [e.id for e in out.edges] == ["b", "z"]
    assert [e.id for e in (await g.neighbors(SAM, edge_type="assigned")).edges] == [
        "b",
        "e1",
        "z",
    ]


async def test_history_and_the_feed_are_decoded_revisions_and_whole_transactions(
    backend,
):
    g = graph(build(backend)[0])
    await g.apply(SEED, request_id="seed")
    await g.apply(
        [PutNode("task", "t1", {"title": "Done"}, at_version(1))], request_id="two"
    )
    revisions = (await g.history("task", "t1")).revisions
    assert [(r.version, r.operation, r.actor) for r in revisions] == [
        (2, "update", "alex"),
        (1, "create", "alex"),
    ]
    assert revisions[0].properties == {"title": "Done"} and revisions[0].ref == T1
    first = await g.history("task", "t1", limit=1)
    assert len(first.revisions) == 1 and first.continuation is not None
    rest = await g.history("task", "t1", limit=1, after=first.continuation)
    assert [r.version for r in rest.revisions] == [1] and rest.continuation is None
    (edge,) = (await g.history("assigned", "e1")).revisions
    assert (edge.source, edge.target) == (T1, SAM)

    page = await g.feed(None, 1)
    (commit,) = page.transactions
    assert {c.ref for c in commit.changes} == {SAM, T1, Ref("assigned", "e1")}
    assert all(c.operation == "create" for c in commit.changes)
    tail = await g.feed(page.next, 10)
    (second,) = tail.transactions
    assert [(c.ref, c.operation, c.version) for c in second.changes] == [
        (T1, "update", 2)
    ]
    assert (await g.feed(tail.next)).transactions == ()
    assert (await g.feed(commit.position, 10)).transactions == tail.transactions


async def test_history_needs_declaration_and_scope_must_be_live(backend):
    settings = {"graph_data": {"graph": "work", "node_types": {"task": {}}}}
    ctx, gate, capture, _ = build(backend, settings)
    g = graph(ctx)
    with pytest.raises(GraphError, match="capability_unavailable"):
        await g.history("task", "x")
    with pytest.raises(GraphError, match="capability_unavailable"):
        await g.feed()
    await g.apply([PutNode("task", "a", {})], request_id="a")
    assert await g.get_node("task", "a") is not None
    gate.live = False
    with pytest.raises(GraphError, match="permission_denied"):
        await g.get_node("task", "a")
    assert capture.frames[-1][2] == "permission_denied"


async def test_sqlite_store_is_durable_across_instances(tmp_path: Path):
    g = graph(build(lambda spec: SqliteGraphStore(tmp_path / "graph.sqlite3"))[0])
    await g.apply(SEED, request_id="seed")
    again = SqliteGraphStore(tmp_path / "graph.sqlite3")
    assert must(await again.get_node(SAM)).properties == {"name": "Sam"}


def test_declaration_and_admission():
    with pytest.raises(GraphError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS)
    for bad in (
        {},
        {"graph": "Bad"},
        {"graph": "g", "x": 1},
        {"graph": "g", "history": 1},
        {"graph": "g", "node_types": ["a"]},
    ):
        with pytest.raises(GraphError, match="invalid_request"):
            parse_graph(bad)
