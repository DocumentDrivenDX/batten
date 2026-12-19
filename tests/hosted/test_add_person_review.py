"""SD-033 after review: a roster login that passes to somebody else, an upgrade at the same
time as an add, and the half state such an upgrade could leave. On a PostgreSQL 18 cluster
that imitates Lakebase; fabricated people and ids. Nothing here ran on a workspace."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.umf_postgres.local import _prepared_tables
from batten.umf_postgres.local.tables import add_person, apply_upgrade, plan_upgrade
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from table_deployment import (
    ANA,
    BEN,
    CAM,
    MODEL,
    PEOPLE,
    SUBJECTS,
    unseeded,
    with_text_column,
)
from test_add_person import DAN, INSTALLED, add, place
from test_served_tables import Place, cohort, running, submit
from test_tables_install import Operator

pytestmark = pytest.mark.integration

__all__ = ["cohort", "lakebase_fake", "place"]


# A login that passes to somebody else, on the roster.


async def test_a_roster_login_added_under_another_user_id_refuses_the_start(
    place: Place, tmp_path: Path
) -> None:
    """Cam was added with user id 3 and wrote a row. The roster then gives the login to user
    id 9. Without the check at start, the new person acts as Cam's role and reads that row."""
    add(place.fake, place.database)
    async with running(place.app()) as client:
        assert (await submit(client, CAM, "chair")).status_code == 200
    passed = Place(
        place.fake,
        place.database,
        tmp_path / "passed",
        "standalone",
        people=roster_with(CAM, "9@456"),
    )
    with pytest.raises(ValueError, match="another workspace user id"):
        async with running(passed.app()):
            pytest.fail("the host started")


def roster_with(person: str, subject: str) -> dict[str, object]:
    """The usual roster, with `person` bound to another workspace user id."""
    given = {**SUBJECTS, person: subject}
    return {
        "identityBindings": [
            {"principal": p, "subject": s, "key": f"key-{s}"} for p, s in given.items()
        ],
        "roles": [
            {"role": "member", "principals": [ANA, BEN, CAM]},
            {"role": "reviewer", "principals": [BEN]},
        ],
    }


# An upgrade and an add at the same time.


def overlapping(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, dsn: str
) -> dict[str, Any]:
    """Let an add start while the upgrade is between its read of the installation and its
    write: it commits then unless the upgrade holds the lock."""
    original, seen = getattr(module, name), {}

    def run_add() -> None:
        with psycopg.connect(dsn, autocommit=True) as db:
            seen["add"] = add_person(db, DAN, "4", [], APP)

    def applying(*args: Any, **kwargs: Any) -> Any:
        if "thread" not in seen:
            seen["thread"] = threading.Thread(target=run_add)
            seen["thread"].start()
            seen["thread"].join(timeout=2.0)  # returns at once if nothing blocks it
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, applying)
    return seen


async def test_an_upgrade_and_an_add_at_once_keep_the_person(
    place: Place, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import umf_access.lifecycle

    dsn = place.fake.provisioning_dsn(place.database)
    seen = overlapping(monkeypatch, umf_access.lifecycle, "apply_table_migration", dsn)
    upgrade = tmp_path / "next.umf.json"
    upgrade.write_bytes(with_text_column(MODEL.read_bytes(), "note"))
    with psycopg.connect(dsn, autocommit=True) as db:
        plan, new, head = plan_upgrade(db, MODEL, upgrade, "002")
        apply_upgrade(db, plan, new, plan["digest"], head, APP)
    seen["thread"].join()
    assert seen["add"]["status"] == "added"
    people = place.sql("SELECT metadata->'people' FROM batten_tables.installation")
    assert people == [({**INSTALLED, DAN: "approval_u4"},)]


def test_a_prepared_upgrade_and_an_add_at_once_keep_the_person(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = unseeded()
    operator = Operator(
        tmp_path, monkeypatch, capsys, first, with_text_column(first, "note")
    )
    with lakebase_fake.database() as name:
        dsn = lakebase_fake.provisioning_dsn(name)
        monkeypatch.setenv("BATTEN_PROVISION_DATABASE_URL", dsn)
        head = operator.install()
        seen = overlapping(
            monkeypatch, _prepared_tables, "apply_prepared_table_migration", dsn
        )
        operator.upgrade(2, head)
        seen["thread"].join()
        assert seen["add"]["status"] == "added"
        with psycopg.connect(dsn) as db:
            people = db.execute(
                "SELECT metadata->'people' FROM batten_tables.installation"
            ).fetchone()
        assert people == ({**PEOPLE, DAN: "approval_u4"},)


async def test_a_half_state_is_repaired_by_the_same_arguments(place: Place) -> None:
    """`people` lost the person while the role and the record stayed, as an upgrade without
    the lock could leave it. The gate ignores the record meanwhile; a rerun puts them back."""
    add(place.fake, place.database)
    place.sql(
        "UPDATE batten_tables.installation"
        f" SET metadata = metadata #- '{{people,{CAM}}}' RETURNING 1"
    )
    assert add(place.fake, place.database)["status"] == "repaired"
    assert add(place.fake, place.database)["status"] == "unchanged"
    async with running(place.app()) as client:
        assert (await submit(client, CAM, "chair")).status_code == 200
