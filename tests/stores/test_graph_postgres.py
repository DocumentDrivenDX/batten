"""PostgresGraphStore where SQLite cannot follow: several instances on one database,
isolation between graphs, lost commit responses, locks and privileges."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from batten.graph import GraphError, PutNode
from batten.postgres import ConnectionSource, SourceSettings, StoreUnavailable
from batten.postgres.graph import PostgresGraphStore
from pgsupport import SCHEMA, q

pytestmark = pytest.mark.integration
NOW = datetime(2026, 1, 1, tzinfo=UTC)
Make = Callable[..., PostgresGraphStore]


@pytest.fixture
async def make(store_database: str) -> AsyncIterator[Make]:
    sources: list[ConnectionSource] = []

    def new(
        scope: str = "app", graph: str = "work", **settings: Any
    ) -> PostgresGraphStore:
        source = ConnectionSource(
            SourceSettings(store_database, SCHEMA, max_size=2, **settings)
        )
        sources.append(source)
        return PostgresGraphStore(source, scope, graph)

    yield new
    for source in sources:
        await source.aclose()


async def put(store: PostgresGraphStore, id: str, key: str, expect: int | None = None):
    return await store.apply([PutNode(id, "t", {"k": key})], key, "x", NOW, True)


async def test_scopes_and_graphs_never_see_each_others_rows(make):
    a, b, c = make("app", "work"), make("app", "other"), make("elsewhere", "work")
    await put(a, "n", "k")
    for other in (b, c):
        assert await other.get_node("n") is None
        assert await other.feed(0, 10) == [] and await other.history("node:n", 5) == []
        receipt = await put(other, "n", "k")  # the same receipt key, its own revision 1
        assert receipt.revision == 1


async def test_unreachable_and_closed_sources_are_unavailable_without_native_text(
    make, store_database
):
    store = make()
    await put(store, "n", "k")
    await store._source.aclose()
    assert await store.get_node("n") is not None  # a closed source reopens its pool
    down = PostgresGraphStore(
        ConnectionSource(
            SourceSettings(
                "host=/nonexistent dbname=nope user=nobody",
                SCHEMA,
                acquire_timeout_s=0.5,
            )
        ),
        "app",
        "work",
    )
    for call in (down.get_node("n"), put(down, "n", "k"), down.feed(0, 1)):
        with pytest.raises(GraphError) as caught:
            await call
        assert caught.value.code == "unavailable"
        assert "nonexistent" not in repr(caught.value) + str(caught.value.__cause__)


class Flaky(ConnectionSource):
    """Completes the real COMMIT, then tells the caller the outcome is unknown."""

    def __init__(self, real: ConnectionSource) -> None:
        super().__init__(real.settings)
        self.real, self.lose = real, True

    async def run(self, work, *, retry: bool = True):
        result = await self.real.run(work, retry=retry)
        if self.lose:
            self.lose = False
            raise StoreUnavailable(ambiguous=True)
        return result


async def test_a_lost_commit_response_is_retried_with_the_same_key(
    make, store_database
):
    real = make()
    flaky = Flaky(real._source)
    store = PostgresGraphStore(flaky, "app", "work")
    with pytest.raises(GraphError) as caught:
        await put(store, "n", "k")
    assert caught.value.code == "unavailable"
    receipt = await put(store, "n", "k")  # the retry returns what was committed
    assert (receipt.revision, receipt.changes) == (1, 1)
    assert [r.revision for r in await real.feed(0, 10)] == [1]


async def test_same_receipt_key_from_eight_instances_commits_once(make):
    stores = [make() for _ in range(8)]
    receipts = await asyncio.gather(*(put(s, "n", "same") for s in stores))
    assert {(r.revision, r.changes) for r in receipts} == {(1, 1)}
    assert [r.revision for r in await stores[0].feed(0, 10)] == [1]


async def test_concurrent_writers_and_a_feed_reader_see_every_revision_once(make):
    writers = [make() for _ in range(4)]
    reader = make()
    done = asyncio.Event()

    async def write(index: int) -> None:
        for n in range(10):
            changes = [
                PutNode(f"n{(index + m) % 6}", "t", {"w": index, "n": n})
                for m in range(1 + n % 3)
            ]
            await writers[index].apply(changes, f"w{index}-{n}", "x", NOW, True)

    async def read() -> list[tuple[int, int]]:
        seen: list[tuple[int, int]] = []
        after = 0
        while True:
            finished = done.is_set()
            page = await reader.feed(after, 7)
            for row in page:
                seen.append((row.revision, 1))
            if page:
                after = page[-1].revision
            elif finished:
                return seen
            else:
                await asyncio.sleep(0)

    task = asyncio.create_task(read())
    await asyncio.gather(*(write(i) for i in range(4)))
    done.set()
    seen = await task
    revisions = sorted({r for r, _ in seen})
    assert revisions == list(range(1, 41))
    assert [r for r, _ in seen] == sorted(r for r, _ in seen)  # in order, no repeats
    # Whole commits: each revision has the rows its commit changed.
    page = await reader.feed(0, 100)
    counts = {r: sum(1 for x in page if x.revision == r) for r in revisions}
    assert all(1 <= c <= 3 for c in counts.values())


async def test_version_preconditions_lose_no_update_across_instances(make):
    stores = [make() for _ in range(4)]
    await put(stores[0], "counter", "seed")

    async def bump(store: PostgresGraphStore, index: int) -> None:
        won = 0
        while won < 10:
            node = await store.get_node("counter")
            assert node is not None
            try:
                await store.apply(
                    [PutNode("counter", "t", {"n": node.version}, node.version)],
                    f"b{index}-{node.version}",
                    "x",
                    NOW,
                    True,
                )
                won += 1
            except GraphError as error:
                assert error.code == "precondition_failed"

    await asyncio.gather(*(bump(s, i) for i, s in enumerate(stores)))
    node = await stores[0].get_node("counter")
    assert node is not None and node.version == 41
    versions = [r.version for r in await stores[0].history("node:counter", 100)]
    assert versions == list(range(41, 0, -1))


async def test_a_held_head_lock_gives_unavailable_and_writes_nothing(
    make, pg_server, store_database
):
    import psycopg

    store = make(lock_timeout_ms=200)
    await put(store, "n", "seed")
    name = store_database.split("dbname=")[-1].split()[0]
    with psycopg.connect(pg_server.conninfo("postgres", name)) as admin:
        admin.execute(q(f'SELECT revision FROM "{SCHEMA}".graph_heads FOR UPDATE'))
        with pytest.raises(GraphError) as caught:
            await put(store, "m", "blocked")
        assert caught.value.code == "unavailable"
        admin.rollback()
    assert await store.get_node("m") is None
    assert (await put(store, "m", "blocked")).revision == 2


async def test_the_runtime_role_cannot_rewrite_commits_or_revisions(make, store_source):
    store = make()
    await put(store, "n", "k")
    for table in ("graph_commits", "graph_revisions"):
        for statement in (
            f'UPDATE "{SCHEMA}".{table} SET revision = revision',
            f'DELETE FROM "{SCHEMA}".{table}',
            f'TRUNCATE "{SCHEMA}".{table}',
        ):

            async def change(cur, statement=statement):
                await cur.execute(q(statement))

            with pytest.raises(StoreUnavailable):
                await store_source.run(change, retry=False)
    assert len(await store.feed(0, 10)) == 1
