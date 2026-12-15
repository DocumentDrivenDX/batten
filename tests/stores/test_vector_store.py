"""PostgresVectorStore against the SQLite store: the same answers, and what only the
database can show (readers inside the ranking statement, privileges, faults)."""

from __future__ import annotations

import asyncio
import math
import random
from dataclasses import replace

import psycopg
import pytest
from batten.postgres import (
    ConnectionSource,
    SourceSettings,
    StoreFamily,
    StoreUnavailable,
    migrate,
)
from batten.postgres.vector import COMPONENT as VECTOR
from batten.postgres.vector import PostgresVectorStore
from batten.vector import CollectionSpec, Item, VectorError, can_read
from batten.vector.sqlite import SqliteVectorStore
from pgsupport import LOGIN, PROVISIONER, SCHEMA, TEMPLATE_COMPONENTS, PgServer, q

pytestmark = pytest.mark.integration
PEOPLE = ["ana", "ben", "cy", "dee", "eli"]


def corpus(rng: random.Random, count: int, dims: int) -> list[Item]:
    found = []
    for n in range(count):
        readers = rng.sample([*PEOPLE, "*"], rng.randint(1, 3))
        found.append(
            Item(
                f"item-{n:03d}",
                [rng.randint(-16, 16) / 16 for _ in range(dims)],
                readers,
                {"kind": rng.choice(["a", "b", None]), "n": rng.choice([1, 2.0, True])},
            )
        )
    return found


@pytest.mark.parametrize("metric", ["cosine", "dot", "l2"])
async def test_ranking_agrees_with_the_sqlite_store(
    store_family: StoreFamily, tmp_path, metric
):
    spec = CollectionSpec("docs", 8, metric, ("kind", "n"))
    sqlite = SqliteVectorStore(tmp_path / "v.sqlite3")
    pg = PostgresVectorStore(store_family.source, store_family.scope)
    rng = random.Random(7)
    items = corpus(rng, 120, 8)
    for store in (sqlite, pg):
        for item in items:
            await store.upsert(spec, [item], item.readers[0].replace("*", "anyone"))
    for _ in range(40):
        vector = tuple(rng.randint(-16, 16) / 16 for _ in range(8))
        who = rng.choice([*PEOPLE, "stranger"])
        filt = rng.choice([{}, {"kind": "a"}, {"kind": None}, {"n": 1}, {"n": True}])
        want = await sqlite.query(spec, vector, 15, filt, who)
        got = await pg.query(spec, vector, 15, filt, who)
        assert len(got) == len(want)
        for a, b in zip(got, want, strict=True):
            assert math.isclose(a.score, b.score, rel_tol=1e-5, abs_tol=1e-6)
            assert a.fields == b.fields
        scores = [m.score for m in want]
        if all(abs(x - y) > 1e-5 for x, y in zip(scores, scores[1:], strict=False)):
            assert [m.id for m in got] == [m.id for m in want]


async def test_the_result_is_exactly_what_the_caller_may_read(
    store_family: StoreFamily,
):
    """`LIMIT k` yields k readable rows: nothing unreadable is ranked first and dropped."""
    spec = CollectionSpec("docs", 3)
    store = PostgresVectorStore(store_family.source, store_family.scope)
    rng = random.Random(3)
    held: dict[str, Item] = {}
    for n in range(80):
        readers = rng.sample([*PEOPLE, "*"], rng.randint(1, 2))
        item = Item(f"i{n:02d}", [rng.random() + 0.1 for _ in range(3)], readers)
        held[item.id] = item
        await store.upsert(spec, [item], readers[0] if readers[0] != "*" else "x")
    for who in [*PEOPLE, "stranger"]:
        readable = {i for i, v in held.items() if can_read(v.readers, who)}
        for k in (1, 5, 200):
            got = await store.query(spec, (1.0, 1.0, 1.0), k, {}, who)
            assert {m.id for m in got} <= readable
            assert len(got) == min(k, len(readable))


async def test_a_batch_with_one_forbidden_id_changes_nothing(
    store_family: StoreFamily,
):
    spec = CollectionSpec("docs", 2)
    store = PostgresVectorStore(store_family.source, store_family.scope)
    await store.upsert(spec, [Item("keep", [1, 0], ["ana"])], "ana")
    with pytest.raises(VectorError, match="permission_denied"):
        await store.upsert(
            spec,
            [Item("fresh", [0, 1], ["*"]), Item("keep", [0, 1], ["*"])],
            "ben",
        )
    assert [m.id for m in await store.query(spec, (1, 1), 9, {}, "ana")] == ["keep"]
    assert await store.query(spec, (1, 1), 9, {}, "ben") == []
    with pytest.raises(VectorError, match="permission_denied"):
        await store.delete(spec, ["keep"], "ben")


async def test_scopes_and_collections_do_not_leak(store_family: StoreFamily):
    spec_a, spec_b = CollectionSpec("one", 2), CollectionSpec("two", 2)
    first = PostgresVectorStore(store_family.source, "app-one")
    second = PostgresVectorStore(store_family.source, "app-two")
    await first.upsert(spec_a, [Item("same", [1, 0], ["*"])], "x")
    assert await second.query(spec_a, (1, 0), 5, {}, "x") == []
    assert await first.query(spec_b, (1, 0), 5, {}, "x") == []
    await second.upsert(spec_a, [Item("same", [0, 1], ["*"])], "x")  # no conflict
    assert await first.delete(spec_a, ["same"], "x") == 1
    assert [m.id for m in await second.query(spec_a, (0, 1), 5, {}, "x")] == ["same"]


async def test_zero_vectors_score_zero_for_cosine(store_family: StoreFamily):
    spec = CollectionSpec("docs", 2, "cosine")
    store = PostgresVectorStore(store_family.source, store_family.scope)
    await store.upsert(spec, [Item("z", [0, 0], ["*"]), Item("a", [1, 0], ["*"])], "x")
    got = await store.query(spec, (1, 0), 5, {}, "x")
    assert [(m.id, round(m.score, 6)) for m in got] == [("a", 1.0), ("z", 0.0)]
    assert [m.score for m in await store.query(spec, (0, 0), 5, {}, "x")] == [0.0, 0.0]


async def test_text_round_trips_and_a_stale_dimension_is_skipped(
    store_family: StoreFamily,
):
    store = PostgresVectorStore(store_family.source, store_family.scope)
    old = CollectionSpec("docs", 2, "cosine", ("t",))
    text = "héllo \U0001f600   " + "x" * 5000
    await store.upsert(old, [Item("a", [1, 0], ["*"], {"t": text})], "x")
    assert (await store.query(old, (1, 0), 1, {"t": text}, "x"))[0].fields == {
        "t": text
    }
    wider = CollectionSpec("docs", 3, "cosine", ("t",))
    assert await store.query(wider, (1, 0, 0), 5, {}, "x") == []


async def test_a_database_failure_is_unavailable_without_native_text(
    store_database: str, store_family: StoreFamily
):
    spec = CollectionSpec("docs", 2)
    tight = ConnectionSource(
        SourceSettings(store_database, SCHEMA, max_size=1, acquire_timeout_s=0.2)
    )
    await tight.prepare(TEMPLATE_COMPONENTS)
    store = PostgresVectorStore(tight, "x", scan_timeout_ms=100)
    await store.upsert(spec, [Item("a", [1, 0], ["*"])], "x")

    async def hold(cur):
        await asyncio.sleep(1)

    holder = asyncio.ensure_future(tight.run(hold))
    await asyncio.sleep(0.05)
    try:
        with pytest.raises(StoreUnavailable) as caught:  # the pool is exhausted
            await store.query(spec, (1, 0), 1, {}, "x")
        assert str(caught.value) == "store unavailable"
    finally:
        await holder
        await tight.aclose()


async def test_the_runtime_role_cannot_create_in_the_store_schema(
    store_family: StoreFamily,
):
    async def work(cur):
        await cur.execute(q(f'CREATE TABLE "{SCHEMA}".sneaky (x int)'))

    with pytest.raises(StoreUnavailable):
        await store_family.source.run(work)


@pytest.mark.parametrize("tiny", [1e-40, 1e-45, 1e-300])
async def test_a_value_below_float32_range_is_stored_or_refused_by_the_client(
    store_family: StoreFamily, tiny
):
    spec = CollectionSpec("docs", 2)
    store = PostgresVectorStore(store_family.source, store_family.scope)
    await store.upsert(spec, [Item("t", [tiny, 1], ["*"])], "x")
    assert [m.id for m in await store.query(spec, (0, 1), 1, {}, "x")] == ["t"]


async def test_both_stores_match_the_same_items_by_keyword(
    store_family: StoreFamily, tmp_path
):
    spec = CollectionSpec("docs", 2, text=True)
    sqlite = SqliteVectorStore(tmp_path / "v.sqlite3")
    pg = PostgresVectorStore(store_family.source, store_family.scope)
    rng = random.Random(11)
    vocabulary = ["rent", "lease", "5kg", "1e5", "café", "你好", "the", "x"]
    for n in range(60):
        readers = rng.sample([*PEOPLE, "*"], rng.randint(1, 2))
        text = rng.choice([" ", "-", "/", "@"]).join(rng.choices(vocabulary, k=5))
        item = Item(f"i{n:02d}", [1, 0], readers, text=text)
        for store in (sqlite, pg):
            await store.upsert(spec, [item], readers[0])
    for _ in range(40):
        terms = tuple(rng.sample(vocabulary, rng.randint(1, 3)))
        who = rng.choice([*PEOPLE, "stranger"])
        want = {m.id for m in await sqlite.search(spec, terms, 100, {}, who)}
        assert {m.id for m in await pg.search(spec, terms, 100, {}, who)} == want


async def test_an_installed_vector_store_gains_keyword_search(
    pg_server: PgServer, new_database
):
    """From migration 1 with rows: an old host keeps running, its items are found once they
    are upserted with text."""
    name = new_database(False)
    with psycopg.connect(
        pg_server.conninfo("postgres", name), autocommit=True
    ) as admin:
        admin.execute("CREATE EXTENSION vector")
    first = replace(VECTOR, migrations=VECTOR.migrations[:1])
    provisioner = pg_server.conninfo(PROVISIONER, name)

    def source() -> ConnectionSource:
        return ConnectionSource(SourceSettings(pg_server.conninfo(LOGIN, name), SCHEMA))

    await migrate(provisioner, SCHEMA, [LOGIN], [first])
    early = source()
    with pytest.raises(ValueError, match="vector"):
        await early.prepare([VECTOR])
    await early.aclose()
    with psycopg.connect(
        pg_server.conninfo("postgres", name), autocommit=True
    ) as admin:
        admin.execute(
            q(
                f"INSERT INTO {SCHEMA}.vector_items VALUES"
                " ('app','docs','a','[1,0]','{}','{}','{ana}')"
            )
        )
    assert await migrate(provisioner, SCHEMA, [LOGIN], [VECTOR]) == {"vector": 2}
    old, new = source(), source()
    try:
        await old.prepare([first])
        await new.prepare([VECTOR])
        spec = CollectionSpec("docs", 2, text=True)
        store = PostgresVectorStore(new, "app")
        assert [m.id for m in await store.query(spec, (1, 0), 5, {}, "ana")] == ["a"]
        assert await store.search(spec, ("boat",), 5, {}, "ana") == []
        await store.upsert(spec, [Item("a", [1, 0], ["ana"], {}, "Boat")], "ana")
        assert [m.id for m in await store.search(spec, ("boat",), 5, {}, "ana")] == [
            "a"
        ]
        assert await store.search(spec, ("boat",), 5, {}, "ben") == []
    finally:
        await old.aclose()
        await new.aclose()
