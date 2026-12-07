"""The store contract itself, on every backend: the cases where a second store could drift
from the SQLite one (ordering, version preconditions, values, whole-commit feeds)."""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import product

import graphstores
import pytest
from batten.graph import (
    Change,
    DeleteEdge,
    DeleteNode,
    GraphError,
    PutEdge,
    PutNode,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


async def put(store, changes: list[Change], key: str, history: bool = True):
    return await store.apply(changes, key, "alex", NOW, history)


async def refused(store, changes: list[Change], key: str) -> str:
    with pytest.raises(GraphError) as caught:
        await put(store, changes, key)
    return caught.value.code


async def test_a_second_handle_sees_commits_and_replays_the_first_receipt():
    first, second = graphstores.make(), graphstores.make()
    receipt = await put(first, [PutNode("a", "t", {"n": 1})], "k")
    node = await second.get_node("a")
    assert node is not None and node.properties == {"n": 1}
    assert await put(second, [PutNode("a", "t", {"n": 1})], "k") == receipt


@pytest.mark.parametrize("kind", ["node", "edge"])
async def test_expect_matrix_for_puts_and_deletes(kind):
    store = graphstores.make()
    await put(store, [PutNode("a", "t"), PutNode("b", "t")], "seed")

    def make(id: str, expect: int | None) -> PutNode | PutEdge:
        if kind == "node":
            return PutNode(id, "t", {}, expect)
        return PutEdge(id, "t", "a", "b", {}, expect)

    n = 0
    for present, expect in product((False, True), (None, 0, 1, 2)):
        n += 1
        id = f"x{n}"
        if present:
            await put(store, [make(id, None)], f"c{n}")
        ok = expect is None or (expect == 1 if present else expect == 0)
        code = await refused(store, [make(id, expect)], f"p{n}") if not ok else None
        if ok:
            await put(store, [make(id, expect)], f"p{n}")
        assert code in (None, "precondition_failed")
        delete = DeleteNode if kind == "node" else DeleteEdge
        for tag, want in (("d", expect), ("e", None)):
            m = f"{id}{tag}"
            if present:
                await put(store, [make(m, None)], f"q{m}")
            current = 2 if present and ok else 1 if present else 0
            if tag == "d":
                current = 1 if present else 0
            good = current > 0 and (want is None or want == 1)
            result = (
                await refused(store, [delete(m, want)], f"r{m}") if not good else None
            )
            if good:
                await put(store, [delete(m, want)], f"r{m}")
            assert result in (None, "precondition_failed")


async def test_two_changes_to_one_entity_in_one_apply_see_each_other():
    store = graphstores.make()
    await put(
        store,
        [PutNode("a", "t", {}, 0), PutNode("a", "t", {"v": 2}, 1)],
        "two",
    )
    node = await store.get_node("a")
    assert node is not None and (node.version, node.properties) == (2, {"v": 2})
    await put(store, [PutNode("b", "t")], "b")
    await put(store, [PutEdge("e", "t", "a", "b")], "e")
    await put(store, [DeleteEdge("e"), DeleteNode("a")], "gone")
    assert await store.get_node("a") is None
    assert await refused(store, [DeleteNode("b"), PutEdge("e", "t", "b", "b")], "bad")
    assert await refused(
        store, [PutNode("c", "t", {}, 1), PutNode("c", "t", {}, 0)], "r"
    )


async def test_a_deleted_entity_restarts_at_version_one():
    store = graphstores.make()
    await put(store, [PutNode("a", "t")], "1")
    await put(store, [PutNode("a", "t", {"x": 1}, 1)], "2")
    await put(store, [DeleteNode("a", 2)], "3")
    await put(store, [PutNode("a", "t", {}, 0)], "4")
    node = await store.get_node("a")
    assert node is not None and node.version == 1
    history = await store.history("node:a", 10)
    assert [(r.version, r.operation) for r in history] == [
        (1, "put"),
        (2, "delete"),
        (2, "put"),
        (1, "put"),
    ]
    assert history[1].properties == {"x": 1}  # a delete keeps the properties it removed


async def test_edges_come_back_in_byte_order_of_their_ids():
    store = graphstores.make()
    ids = ["e-1", "e.1", "e_1", "e:1", "E1", "e1", "e10", "e2", "Zed", "a"]
    await put(store, [PutNode("n", "t")], "n")
    await put(store, [PutEdge(i, "t", "n", "n") for i in ids], "edges")
    assert [e.id for e in await store.edges("n", "out", None, 100)] == sorted(ids)
    assert [e.id for e in await store.edges("n", "out", None, 3)] == sorted(ids)[:3]


async def test_directions_types_and_self_loops():
    store = graphstores.make()
    await put(store, [PutNode("a", "t"), PutNode("b", "t")], "n")
    await put(
        store,
        [
            PutEdge("loop", "x", "a", "a"),
            PutEdge("ab", "x", "a", "b"),
            PutEdge("ba", "y", "b", "a"),
        ],
        "e",
    )

    async def found(direction: str, kind: str | None, limit: int = 10) -> list[str]:
        return [e.id for e in await store.edges("a", direction, kind, limit)]

    assert await found("out", None) == ["ab", "loop"]
    assert await found("in", None) == ["ba", "loop"]
    assert await found("both", None) == ["ab", "ba", "loop"]  # the self-loop once
    assert await found("both", "x") == ["ab", "loop"]
    assert await found("both", None, 2) == ["ab", "ba"]
    assert await found("in", "x") == ["loop"]


async def test_values_round_trip_exactly():
    store = graphstores.make()
    props = {
        "nul": "a\u0000b",
        "list": ["x\u0000", "é", "日本語", 2**70, -(2**63) - 1],
        "big": 2**70,
        "float": 1e308,
        "tiny": 5e-324,
        "flag": True,
        "none": None,
        "text": 'tab\tquote"back\\slash 🙂',
    }
    await put(store, [PutNode("a", "t", props)], "v")
    node = await store.get_node("a")
    assert node is not None and node.properties == props
    (revision,) = await store.history("node:a", 1)
    assert revision.properties == props


async def test_feed_pages_whole_commits_and_skips_unrecorded_ones():
    store = graphstores.make()
    await put(store, [PutNode("a", "t"), PutNode("b", "t")], "1")
    await put(store, [PutNode("c", "t")], "2", history=False)
    await put(store, [PutNode("d", "t"), PutNode("e", "t"), PutNode("f", "t")], "3")
    first = await store.feed(0, 1)
    assert [r.revision for r in first] == [1, 1]
    rest = await store.feed(1, 1)
    assert [r.revision for r in rest] == [3, 3, 3]  # revision 2 wrote no history
    assert [r.entity for r in rest] == ["node:d", "node:e", "node:f"]
    assert await store.feed(3, 10) == [] and await store.feed(99, 10) == []
    assert [r.revision for r in await store.feed(0, 10)] == [1, 1, 3, 3, 3]
    assert first[0].at == NOW and first[0].at.tzinfo is not None


async def test_a_failed_apply_consumes_no_revision_and_leaves_its_key_unused():
    store = graphstores.make()
    await put(store, [PutNode("a", "t")], "1")
    assert await refused(store, [PutNode("z", "t"), PutNode("a", "t", {}, 9)], "k")
    assert await store.get_node("z") is None
    receipt = await put(store, [PutNode("z", "t")], "k")
    assert receipt.revision == 2


async def test_get_edge_and_missing_reads():
    store = graphstores.make()
    await put(store, [PutNode("a", "t"), PutEdge("e", "x", "a", "a", {"w": 1})], "1")
    edge = await store.get_edge("e")
    assert edge is not None and (edge.source, edge.properties) == ("a", {"w": 1})
    assert await store.get_edge("nope") is None and await store.get_node("nope") is None
    assert await store.edges("nope", "both", None, 5) == []
    assert await store.history("node:nope", 5) == []
