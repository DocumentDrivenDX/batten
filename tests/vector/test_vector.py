from typing import Any

import pytest
from batten.capabilities import HostCapabilities, VectorBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.postgres.vector import PostgresVectorStore
from batten.vector import Item, Limits, VectorError, collection, parse_collections
from batten.vector.sqlite import SqliteVectorStore, score

SETTINGS = {
    "vector_search": {
        "collections": [
            {"id": "docs", "dimensions": 3, "filter_fields": ["kind", "year"]},
            {"id": "geo", "dimensions": 2, "metric": "l2"},
        ]
    }
}


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status, mutation))


def wrong(value) -> Any:
    return value


@pytest.fixture(
    params=["sqlite", pytest.param("postgres", marks=pytest.mark.integration)]
)
def make_store(request, tmp_path):
    """A new handle on the same state each call, for either provider."""
    if request.param == "sqlite":
        return lambda: SqliteVectorStore(tmp_path / "vectors.sqlite3")
    family = request.getfixturevalue("store_family")
    return lambda: PostgresVectorStore(family.source, family.scope)


def build(make_store, who="sam", limits=Limits()):
    gate, capture = Gate(), Capture()
    store = make_store()
    caps = HostCapabilities(
        gate, capture, SETTINGS, vector=VectorBindingConfig(store, limits)
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor(who), "req-1", 10**9, "l")
    return caps.context(scope), gate, capture


ITEMS = [
    Item("a", [1, 0, 0], ["*"], {"kind": "note", "year": 2025}),
    Item("b", [0.9, 0.1, 0], ["sam", "kim"], {"kind": "memo", "year": 2025}),
    Item("c", [0, 1, 0], ["kim"], {"kind": "note", "year": 2024}),
]


async def test_upsert_and_ranked_query_with_filter(make_store):
    ctx, _, capture = build(make_store)
    docs = collection(ctx, "docs")
    assert await docs.upsert([ITEMS[0], ITEMS[1]]) == 2
    kim, *_ = build(make_store, "kim")
    await collection(kim, "docs").upsert([ITEMS[2]])
    found = await docs.query([1, 0, 0], k=5)
    assert [m.id for m in found] == ["a", "b"]  # c is kim's alone
    assert found[0].score == pytest.approx(1.0) and found[0].fields["kind"] == "note"
    assert [m.id for m in await docs.query([1, 0, 0], k=1)] == ["a"]
    assert [m.id for m in await docs.query([1, 0, 0], filter={"kind": "memo"})] == ["b"]
    assert await docs.query([1, 0, 0], filter={"year": 1999}) == []
    assert ("sam", "vector:query:docs", "ok", False) in capture.frames
    assert "0.9" not in repr(capture.frames)


async def test_a_query_never_returns_what_the_caller_cannot_read(make_store):
    sam, *_ = build(make_store, "sam")
    kim, *_ = build(make_store, "kim")
    zoe, *_ = build(make_store, "zoe")
    await collection(sam, "docs").upsert([ITEMS[0], ITEMS[1]])
    await collection(kim, "docs").upsert([ITEMS[2]])
    assert {m.id for m in await collection(kim, "docs").query([1, 1, 0], k=9)} == {
        "a",
        "b",
        "c",
    }
    assert {m.id for m in await collection(sam, "docs").query([1, 1, 0], k=9)} == {
        "a",
        "b",
    }
    assert {m.id for m in await collection(zoe, "docs").query([1, 1, 0], k=9)} == {"a"}
    with pytest.raises(
        VectorError, match="permission_denied"
    ):  # cannot replace or delete
        await collection(zoe, "docs").upsert([Item("b", [0, 0, 1], ["*"])])
    with pytest.raises(VectorError, match="permission_denied"):
        await collection(zoe, "docs").delete(["c"])
    assert await collection(kim, "docs").delete(["c", "missing"]) == 1
    assert (
        await collection(sam, "docs").upsert([Item("a", [0, 0, 1], ["sam"])]) == 1
    )  # may replace


def test_metrics_score_higher_is_better():
    assert score("cosine", [1, 0], [2, 0]) == pytest.approx(1.0)
    assert score("cosine", [0, 0], [1, 0]) == 0.0
    assert score("dot", [1, 2], [3, 4]) == 11
    assert score("l2", [0, 0], [3, 4]) == -5.0


async def test_l2_ranks_nearest_first(make_store):
    ctx, *_ = build(make_store)
    geo = collection(ctx, "geo")
    await geo.upsert([Item("near", [1, 1], ["*"]), Item("far", [9, 9], ["*"])])
    assert [m.id for m in await geo.query([0, 0], k=2)] == ["near", "far"]


async def test_refusals_carry_stable_codes(make_store):
    ctx, gate, capture = build(make_store, limits=Limits(max_k=3, max_batch=2))
    docs = collection(ctx, "docs")
    with pytest.raises(VectorError, match="unknown_collection"):
        collection(ctx, "nope")
    for bad in (
        [1, 0],
        [1, 0, 0, 0],
        [1, 0, "x"],
        [1, 0, float("nan")],
        [1, 0, True],
        "abc",
    ):
        with pytest.raises(VectorError, match="invalid_value"):
            await docs.query(wrong(bad), k=1)
        with pytest.raises(VectorError, match="invalid_value"):
            await docs.upsert([Item("x", wrong(bad), ["*"])])
    with pytest.raises(VectorError, match="invalid_value"):  # undeclared filter field
        await docs.query([1, 0, 0], k=1, filter={"secret": 1})
    with pytest.raises(VectorError, match="invalid_value"):
        await docs.upsert([Item("x", [1, 0, 0], ["*"], {"secret": 1})])
    with pytest.raises(VectorError, match="invalid_value"):
        await docs.query([1, 0, 0], k=1, filter={"kind": wrong({"a": 1})})
    with pytest.raises(VectorError, match="limit_exceeded"):
        await docs.query([1, 0, 0], k=4)
    with pytest.raises(VectorError, match="limit_exceeded"):
        await docs.upsert([Item(str(i), [1, 0, 0], ["*"]) for i in range(3)])
    with pytest.raises(VectorError, match="limit_exceeded"):
        await docs.delete([])
    for bad_item in (
        Item("bad id", [1, 0, 0], ["*"]),
        Item("x", [1, 0, 0], []),
        Item("x", [1, 0, 0], wrong("sam")),
        Item("x", [1, 0, 0], [""]),
    ):
        with pytest.raises(VectorError, match="invalid_request"):
            await docs.upsert([bad_item])
    with pytest.raises(VectorError, match="invalid_request"):
        await docs.upsert([Item("x", [1, 0, 0], ["*"]), Item("x", [0, 1, 0], ["*"])])
    with pytest.raises(VectorError, match="invalid_request"):
        await docs.query([1, 0, 0], k=0)
    gate.live = False
    with pytest.raises(VectorError, match="permission_denied"):
        await docs.query([1, 0, 0], k=1)
    assert capture.frames[-1][2] == "permission_denied"


async def test_backend_failures_are_unavailable(make_store):
    class Down:
        async def query(self, *args):
            raise OSError("down")

    gate, capture = Gate(), Capture()
    caps = HostCapabilities(
        gate, capture, SETTINGS, vector=VectorBindingConfig(wrong(Down()))
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "r", 10**9, "l")
    with pytest.raises(VectorError, match="unavailable"):
        await collection(caps.context(scope), "docs").query([1, 0, 0])


async def test_store_is_durable_across_instances(make_store):
    ctx, *_ = build(make_store)
    await collection(ctx, "docs").upsert([ITEMS[0]])
    again, *_ = build(make_store)
    assert [m.id for m in await collection(again, "docs").query([1, 0, 0])] == ["a"]


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"collections": "x"},
        {"collections": [{"id": "A", "dimensions": 3}]},
        {"collections": [{"id": "a", "dimensions": 0}]},
        {"collections": [{"id": "a", "dimensions": 3, "metric": "hamming"}]},
        {"collections": [{"id": "a", "dimensions": 3, "filter_fields": "x"}]},
        {"collections": [{"id": "a", "dimensions": 3, "filter_fields": ["x", "x"]}]},
        {"collections": [{"id": "a", "dimensions": 3, "extra": 1}]},
        {"collections": [{"id": "a", "dimensions": 3}] * 2},
    ],
)
def test_bad_declarations_are_refused(bad):
    with pytest.raises(VectorError, match="invalid_request"):
        parse_collections(bad)


def test_admission_needs_a_binding():
    with pytest.raises(VectorError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS)


@pytest.mark.parametrize("value", [float("inf"), -float("inf"), "a\x00b", "\ud800"])
async def test_values_a_store_cannot_hold_are_refused_for_every_provider(
    make_store, value
):
    ctx, *_ = build(make_store)
    docs = collection(ctx, "docs")
    with pytest.raises(VectorError, match="invalid_value"):
        await docs.upsert([Item("x", [1, 0, 0], ["*"], {"kind": value})])
    with pytest.raises(VectorError, match="invalid_value"):
        await docs.query([1, 0, 0], filter={"kind": value})


async def test_vectors_beyond_float32_and_readers_with_nul_are_refused(make_store):
    ctx, *_ = build(make_store)
    docs = collection(ctx, "docs")
    with pytest.raises(VectorError, match="invalid_value"):
        await docs.query([1e39, 0, 0])
    with pytest.raises(VectorError, match="invalid_request"):
        await docs.upsert([Item("x", [1, 0, 0], ["a\x00"])])


async def test_filter_equality_is_type_aware_and_null_matches_missing(make_store):
    ctx, *_ = build(make_store)
    docs = collection(ctx, "docs")
    await docs.upsert([
        Item("one", [1, 0, 0], ["*"], {"year": 1}),
        Item("yes", [1, 0, 0], ["*"], {"year": True}),
        Item("none", [1, 0, 0], ["*"], {"year": None}),
        Item("gone", [1, 0, 0], ["*"], {}),
    ])

    async def ids(**flt):
        return sorted(m.id for m in await docs.query([1, 0, 0], k=9, filter=flt))

    assert await ids(year=1) == ["one"]
    assert await ids(year=1.0) == ["one"]
    assert await ids(year=True) == ["yes"]
    assert await ids(year=None) == ["gone", "none"]
