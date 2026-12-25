from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

import psycopg
import pytest
from batten.umf_postgres.local.tables import apply_upgrade, plan_upgrade
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from pgsupport import q
from table_deployment import ANA, MODEL, headers, with_text_column
from test_served_tables import Place, cohort, install, running

pytestmark = pytest.mark.integration

__all__ = ["cohort", "lakebase_fake"]


def change(place: Place, statement: str) -> None:
    with psycopg.connect(
        place.fake.admin + f" dbname={place.database}", autocommit=True
    ) as db:
        db.execute(q(statement))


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
        assert (before.status_code, before.json()["ready"]) == (200, True)

        upgrade = tmp_path / "next.umf.json"
        upgrade.write_bytes(with_text_column(MODEL.read_bytes(), "note"))
        with psycopg.connect(
            place.fake.provisioning_dsn(place.database), autocommit=True
        ) as db:
            plan, new, head = plan_upgrade(db, MODEL, upgrade, "002")
            apply_upgrade(db, plan, new, plan["digest"], head, APP)

        after = await client.get("/api/readiness", headers=headers(ANA))
        found = after.json()
        assert (after.status_code, found["ready"]) == (503, False)
        assert found["tables"] == "changed"
        assert (found["host"], found["audit"]) == ("running", "ready")
        assert before.json()["tables"] == "ready"


async def test_readiness_says_unavailable_when_the_installation_cannot_be_read(
    place: Place,
) -> None:
    async with running(place.app()) as client:
        change(
            place, "REVOKE USAGE ON SCHEMA batten_tables FROM PUBLIC, batten_app_login"
        )
        lost = await client.get("/api/readiness", headers=headers(ANA))
        found = lost.json()
        assert (lost.status_code, found["ready"]) == (503, False)
        assert (found["tables"], found["audit"]) == ("unavailable", "ready")


async def test_the_tables_are_not_read_when_the_record_cannot_be_written(
    place: Place,
) -> None:
    async with running(place.app()) as client:
        change(place, "ALTER TABLE batten_store.audit_events RENAME TO elsewhere")
        lost = await client.get("/api/readiness", headers=headers(ANA))
        found = lost.json()
        assert (lost.status_code, found["ready"]) == (503, False)
        assert (found["audit"], found["tables"]) == ("unavailable", "unavailable")
