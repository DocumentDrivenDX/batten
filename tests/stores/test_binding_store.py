"""What only the database shows for the binding store: immutability, the activation log,
the composite key, scope isolation and failures that never carry native text."""

from __future__ import annotations

import pytest
from batten.postgres import (
    ConnectionSource,
    SourceSettings,
    StoreFamily,
    StoreUnavailable,
)
from batten.postgres.services import PostgresBindingStore
from batten.services import ServiceBinding, ServicesError
from pgsupport import SCHEMA, TEMPLATE_COMPONENTS, q

pytestmark = pytest.mark.integration
SHA = "a" * 64


def binding(id: str = "r1@x", requirement: str = "r1") -> ServiceBinding:
    return ServiceBinding(id, "req", requirement, "exp", "prod", "res", f"e/{id}", SHA)


async def test_the_runtime_role_cannot_change_or_remove_a_revision(
    store_family: StoreFamily,
):
    store = PostgresBindingStore(store_family.source, store_family.scope)
    await store.issue(binding())
    names = ("service_bindings", "service_activations")
    for statement in (
        "UPDATE {} SET " + "resource_binding = 'x'",
        "DELETE FROM {}",
        "TRUNCATE {}",
    ):
        for name in names:
            text = statement.replace("resource_binding", "resource_binding")
            if name == "service_activations" and "UPDATE" in text:
                text = "UPDATE {} SET actor = 'x'"

            async def work(cur, text=text, name=name):
                await cur.execute(q(text.format(f'"{SCHEMA}".{name}')))

            with pytest.raises(StoreUnavailable):
                await store_family.source.run(work, retry=False)


async def test_every_activation_and_retirement_is_logged(store_family: StoreFamily):
    store = PostgresBindingStore(store_family.source, store_family.scope)
    await store.issue(binding("r1@a"))
    await store.issue(binding("r1@b"))
    await store.activate("r1", "r1@a", "ops")
    await store.activate("r1", "r1@b", "ops")
    await store.retire("r1", "ops")
    await store.retire("r1", "ops")  # nothing to retire: nothing logged

    async def work(cur):
        await cur.execute(
            q(
                f'SELECT binding, action FROM "{SCHEMA}".service_activations ORDER BY seq'
            )
        )
        return await cur.fetchall()

    assert await store_family.source.run(work) == [
        ("r1@a", "activate"),
        ("r1@b", "activate"),
        ("r1@b", "retire"),
    ]


async def test_scopes_do_not_share_revisions_or_activations(store_family: StoreFamily):
    one = PostgresBindingStore(store_family.source, "app-one")
    two = PostgresBindingStore(store_family.source, "app-two")
    await one.issue(binding())
    await one.activate("r1", "r1@x", "ops")
    assert await two.active("r1") is None and await two.history("r1") == []
    with pytest.raises(ServicesError, match="binding_stale"):
        await two.activate("r1", "r1@x", "ops")
    await two.issue(binding())  # the same id in another scope is not a conflict


async def test_concurrent_issues_and_activations_leave_one_answer(
    store_database: str, store_family: StoreFamily
):
    import asyncio

    other = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
    await other.prepare(TEMPLATE_COMPONENTS)
    stores = [
        PostgresBindingStore(store_family.source, store_family.scope),
        PostgresBindingStore(other, store_family.scope),
    ]
    try:
        ids = [f"r1@{n}" for n in range(8)]
        await asyncio.gather(
            *(stores[n % 2].issue(binding(i)) for n, i in enumerate(ids))
        )
        await asyncio.gather(
            *(stores[n % 2].activate("r1", i, f"op{n}") for n, i in enumerate(ids))
        )
        won = await stores[0].active("r1")
        assert won is not None and won.id in ids
        assert await stores[1].active("r1") == won
        # the same id with two contents: one wins, the rest are refused
        clash = [
            ServiceBinding("c@1", "req", "r1", "exp", "prod", f"res-{n}", "e/c", SHA)
            for n in range(6)
        ]
        results = await asyncio.gather(
            *(stores[n % 2].issue(c) for n, c in enumerate(clash)),
            return_exceptions=True,
        )
        refused = [r for r in results if isinstance(r, ServicesError)]
        assert len(refused) == 5 and all(r.code == "artifact_invalid" for r in refused)
    finally:
        await other.aclose()


async def test_a_database_failure_is_store_unavailable_without_native_text(
    store_database: str,
):
    tight = ConnectionSource(
        SourceSettings(store_database, SCHEMA, max_size=1, acquire_timeout_s=0.2)
    )
    await tight.prepare(TEMPLATE_COMPONENTS)
    store = PostgresBindingStore(tight, "x")

    import asyncio

    async def hold(cur):
        await asyncio.sleep(1)

    holder = asyncio.ensure_future(tight.run(hold))
    await asyncio.sleep(0.05)
    try:
        with pytest.raises(ServicesError) as caught:
            await store.active("r1")
        assert str(caught.value) == "store_unavailable"
        assert caught.value.__cause__ is None
    finally:
        await holder
        await tight.aclose()
