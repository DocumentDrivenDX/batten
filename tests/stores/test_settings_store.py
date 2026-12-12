"""person_settings on PostgreSQL: one row per application, person and name."""

from __future__ import annotations

import pytest
from batten.postgres.settings import PostgresSettings
from batten.settings import WAREHOUSE

pytestmark = pytest.mark.integration


async def test_a_choice_is_one_row_per_person_and_application(store_family) -> None:
    store = PostgresSettings(store_family.source, store_family.scope)
    await store.put("sam", WAREHOUSE, "wh-2")
    again = PostgresSettings(store_family.source, store_family.scope)
    assert await again.get("sam", WAREHOUSE) == "wh-2"
    await store.put("kim", WAREHOUSE, "wh-3")
    assert await again.get("sam", WAREHOUSE) == "wh-2"
    assert await again.get("kim", WAREHOUSE) == "wh-3"
    other = PostgresSettings(store_family.source, "other.app")
    assert await other.get("sam", WAREHOUSE) is None
    await again.put("sam", WAREHOUSE, "wh-1")
    assert await store.get("sam", WAREHOUSE) == "wh-1"
