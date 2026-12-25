from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

import psycopg
import pytest
from batten.umf_postgres.local.tables import apply_upgrade, plan_upgrade
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from table_deployment import ANA, MODEL, headers, with_text_column
from test_served_tables import Place, cohort, install, running

pytestmark = pytest.mark.integration

__all__ = ["cohort", "lakebase_fake"]


@pytest.fixture
async def place(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> AsyncGenerator[Place, None]:
    with lakebase_fake.database() as database:
        found = Place(lakebase_fake, database, tmp_path, "embedded")
        await found.provision()
        install(lakebase_fake, database)
        yield found


async def test_readiness_says_when_the_installed_tables_are_no_longer_the_hosts(
    place: Place, tmp_path: Path
) -> None:
    async with running(place.app()) as client:
        before = await client.get("/api/readiness", headers=headers(ANA))
        assert before.status_code == 200
        assert before.json()["tables"] == "ready"

        upgrade = tmp_path / "next.umf.json"
        upgrade.write_bytes(with_text_column(MODEL.read_bytes(), "note"))
        with psycopg.connect(
            place.fake.provisioning_dsn(place.database), autocommit=True
        ) as db:
            plan, new, head = plan_upgrade(db, MODEL, upgrade, "002")
            apply_upgrade(db, plan, new, plan["digest"], head, APP)

        after = await client.get("/api/readiness", headers=headers(ANA))
        assert after.status_code == 503
        found = after.json()
        assert (found["ready"], found["tables"]) == (False, "changed")
        assert (found["host"], found["audit"]) == ("running", "ready")
