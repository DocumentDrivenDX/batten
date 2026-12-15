import sqlite3
from contextlib import closing
from dataclasses import replace
from typing import Any

import pytest
from batten.capabilities import HostCapabilities, VectorBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.postgres.vector import PostgresVectorStore
from batten.vector import (
    Collection,
    Item,
    Limits,
    VectorError,
    collection,
    parse_collections,
)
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


TEXT = {
    "vector_search": {
        "collections": [
            {"id": "pages", "dimensions": 2, "filter_fields": ["kind"], "text": True},
            {"id": "plain", "dimensions": 2},
        ]
    }
}


def pages(make_store, who="sam", name="pages"):
    caps = HostCapabilities(
        Gate(), Capture(), TEXT, vector=VectorBindingConfig(make_store(), Limits())
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor(who), "req-1", 10**9, "l")
    return collection(caps.context(scope), name)


async def found(col, text, **options):
    return [m.id for m in await col.search(text, **options)]


async def test_search_needs_every_word_and_folds_case(make_store):
    docs = pages(make_store)
    await docs.upsert([
        Item("a", [1, 0], ["*"], {"kind": "x"}, "The LEASE runs to June, 2031."),
        Item(
            "b", [1, 0], ["*"], {"kind": "y"}, "lease_holder's notice; foo.example/x-1"
        ),
        Item("c", [1, 0], ["*"], {"kind": "x"}, "Straße İ café 5kg"),
        Item("d", [1, 0], ["*"]),
    ])
    assert sorted(await found(docs, "lease")) == ["a", "b"]
    assert await found(docs, "june Lease") == ["a"]
    assert await found(docs, "lease", filter={"kind": "y"}) == ["b"]
    assert await found(docs, "lease missing") == []
    assert await found(docs, "leas") == []  # no prefixes or stems
    assert await found(docs, "foo example 1 s") == ["b"]  # words, not URL tokens
    assert await found(docs, "STRASSE café 5KG") == ["c"]
    assert await found(docs, "a' & 'b | lease") == []  # syntax is only separators
    await docs.upsert([Item("a", [1, 0], ["*"], {}, "now about boats")])
    assert await found(docs, "june") == [] and await found(docs, "boats") == ["a"]
    await docs.upsert([Item("a", [1, 0], ["*"])])
    assert await found(docs, "boats") == []


async def test_search_returns_k_readable_items_and_no_others(make_store):
    kim, sam = pages(make_store, "kim"), pages(make_store, "sam")
    for start in range(0, 150, 50):
        await kim.upsert([
            Item(f"hidden-{n}", [1, 0], ["kim"], {}, "rent rent rent")
            for n in range(start, start + 50)
        ])
    body = "rent is due at the end of each month under the terms agreed"
    before = [Item(f"s-{n}", [1, 0], ["sam"], {}, body) for n in range(4)]
    await sam.upsert(before)
    got = await sam.search("rent", k=3)
    assert [m.id for m in got] == ["s-0", "s-1", "s-2"]
    assert len(await sam.search("rent", k=9)) == 4
    # What others hold does not move a score.
    await kim.delete([f"hidden-{n}" for n in range(100)])
    assert [m.score for m in await sam.search("rent", k=3)] == [m.score for m in got]


async def test_search_ranks_by_occurrence_and_breaks_ties_by_id(make_store):
    docs = pages(make_store)
    await docs.upsert([
        Item("z", [1, 0], ["*"], {}, "boat boat boat"),
        Item("b", [1, 0], ["*"], {}, "boat and car"),
        Item("a", [1, 0], ["*"], {}, "boat and car"),
    ])
    assert await found(docs, "boat") == ["z", "a", "b"]


async def test_search_refusals(make_store):
    docs, plain = pages(make_store), pages(make_store, name="plain")
    for bad, code in (
        ("", "invalid_value"),
        (" -- ", "invalid_value"),
        (wrong(3), "invalid_value"),
        ("a\x00b", "invalid_value"),
        ("x" * 65_537, "limit_exceeded"),
        (" ".join(f"w{n}" for n in range(65)), "limit_exceeded"),
    ):
        with pytest.raises(VectorError, match=code):
            await docs.search(bad)
    with pytest.raises(VectorError, match="invalid_request"):
        await plain.search("boat")
    with pytest.raises(VectorError, match="invalid_value"):
        await plain.upsert([Item("x", [1, 0], ["*"], {}, "boat")])
    await docs.upsert([Item("big", [1, 0], ["*"], {}, "ΐ " * 32_768)])
    await docs.upsert([Item("long", [1, 0], ["*"], {}, "x" * 65_536)])
    assert await found(docs, "x" * 500) == ["long"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"text": True}, "invalid_request"),
        ({"dimensions": 3}, "invalid_request"),
        ({"filter_fields": ("kind",)}, "invalid_request"),
        ({"id": "other", "text": True}, "unknown_collection"),
    ],
)
async def test_only_the_declared_collection_of_an_id_is_used(make_store, change, code):
    capture = Capture()
    caps = HostCapabilities(
        Gate(), capture, TEXT, vector=VectorBindingConfig(make_store(), Limits())
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")
    vectors = caps.context(scope).vectors()
    plain = vectors.collection("plain")
    forged = Collection(vectors, replace(plain.spec, **change))
    for refused in (
        forged.upsert([Item("x", [1, 0], ["*"], {}, "boat")]),
        forged.search("boat"),
        forged.query([1, 0]),
        forged.delete(["x"]),
    ):
        with pytest.raises(VectorError, match=code):
            await refused
    assert capture.frames == [] and await plain.query([1, 0]) == []


async def test_a_backend_without_search_is_refused_as_unavailable(tmp_path):
    class Vectorless:
        upsert = delete = query = None

    with pytest.raises(VectorError, match="capability_unavailable"):
        await pages(lambda: wrong(Vectorless())).search("boat")


async def test_a_sqlite_file_from_before_search_is_upgraded(tmp_path):
    path = tmp_path / "old.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute(
            "CREATE TABLE items (collection TEXT NOT NULL, id TEXT NOT NULL,"
            " vector TEXT NOT NULL, fields TEXT NOT NULL, readers TEXT NOT NULL,"
            " PRIMARY KEY (collection, id))"
        )
        db.execute("INSERT INTO items VALUES ('pages','a','[1, 0]','{}','[\"*\"]')")
        db.commit()
    docs = pages(lambda: SqliteVectorStore(path))
    assert [m.id for m in await docs.query([1, 0])] == ["a"]
    assert await found(docs, "boat") == []
    await docs.upsert([Item("a", [1, 0], ["*"], {}, "boat")])
    assert await found(pages(lambda: SqliteVectorStore(path)), "boat") == ["a"]
