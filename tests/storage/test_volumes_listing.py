"""Entries a key can never name again are not listed: a colon makes them unreachable."""

from __future__ import annotations

from batten.databricks.volumes import AppSource, VolumeJournal, create_provider
from batten.databricks.volumes.fake import FakeFilesApi
from batten.storage import Any, Limits
from conftest import ROOT, Clock, Grant


async def test_listing_omits_entries_whose_name_holds_a_colon(limits: Limits) -> None:
    """stat and delete refuse a colon, so shallow and recursive listing skip them."""
    fake = FakeFilesApi()
    provider = create_provider(
        AppSource(fake),
        ROOT,
        limits,
        clock=Clock(),
        journal=VolumeJournal(ROOT),
    )
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("plain", b"x", condition=Any())
    # Fabricate the pre-rule state natively: Batten itself refuses such a key now.
    seeded = fake.request(
        "PUT", "files" + ROOT + "/legacy:notes", body=b"x", timeout=1.0
    )
    assert seeded.status == 200
    made = fake.request("PUT", "directories" + ROOT + "/legacy:dir", timeout=1.0)
    assert made.status == 204

    page = await store.list(limit=2)
    assert [item.key for item in page.items] == ["plain"]
    assert page.common_prefixes == ()

    page = await store.list(recursive=True, limit=2)
    assert [item.key for item in page.items] == ["plain"]
    assert page.common_prefixes == ()
    await provider.aclose()
