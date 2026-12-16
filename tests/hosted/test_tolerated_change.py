"""Changing what an installed deployment accepts of the platform: the three tolerated lists,
through UMF's own migration for them. The platform adds an extension, a grant and a function
after the install; every ordinary upgrade is then refused until the operator names them."""

from __future__ import annotations

import json
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from batten.hosting.databricks import _data_commands
from batten.umf_postgres.hosted_tables import read_installation
from batten.umf_postgres.local import _prepared_tables
from batten.umf_postgres.local._deployment import compile_model, raw_binding
from batten.umf_postgres.local.tables import (
    apply_upgrade,
    plan_upgrade,
    tolerated_change,
)
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP
from test_tolerated_functions import (
    MODEL,
    NAMES,
    Desk,
    desk,
    migration_runtime,
    prepared_artifact,
)
from umf_access.lifecycle import ledger
from umf_access.lifecycle.catalog import CatalogError

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not hasattr(ledger, "TOLERATED_CHANGE"),
        reason="UMF 0.10.20 cannot change the lists of an installation; the pin decides",
    ),
]
LATER = "public.grant_later()"
READER = "platform_reader_16408"
WIDER = {
    "toleratedFunctions": sorted([*NAMES, LATER]),
    "toleratedGrantees": [READER],
    "toleratedExtensions": ["vector"],
}
ADDED = {
    "toleratedFunctions": {"add": [LATER], "remove": []},
    "toleratedGrantees": {"add": [READER], "remove": []},
    "toleratedExtensions": {"add": ["vector"], "remove": []},
}


@pytest.fixture
def model(tmp_path: Path) -> Path:
    """The desk's model without seed rows, which the prepared path refuses."""
    document = json.loads(MODEL.read_text())
    document["modules"][0]["extensions"]["umf.tables"]["seedSets"] = []
    path = tmp_path / "unseeded.umf.json"
    path.write_text(json.dumps(document))
    return path


def platform_changes(desk: Desk) -> None:
    """What the platform does later, without asking."""
    desk.platform("CREATE EXTENSION vector")
    desk.platform(
        f"CREATE FUNCTION {LATER} RETURNS event_trigger LANGUAGE plpgsql"
        " SECURITY DEFINER AS 'BEGIN NULL; END'"
    )
    desk.platform(
        f"DO $$ BEGIN CREATE ROLE {READER} NOLOGIN;"
        " EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    schema = desk.configuration(None)["schema"]
    desk.platform(f"GRANT USAGE ON SCHEMA {schema} TO {READER}")
    desk.platform(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {READER}")


Command = Callable[..., int]


@pytest.fixture
def migrate(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Command:
    """`tables-migrate` as the operator runs it against the desk's database."""
    dsn = desk.fake.provisioning_dsn(desk.database)
    monkeypatch.setattr(_data_commands, "provisioning_dsn", lambda _: dsn)
    admitted: Any = SimpleNamespace(data=SimpleNamespace(tables=True))

    def run(*options: str) -> int:
        argv = ["bundle", "deployment", "--login", APP, *options]
        return _data_commands.tables_command(argv, lambda *_: admitted)

    return run


class Change:
    """The files of one prepared change of the lists, written as an author would."""

    def __init__(
        self, desk: Desk, model: Path, folder: Path, plans: list[Any], lists: Any
    ):
        with desk.operator() as db:
            self.plan, bundle, self.head = plan_upgrade(
                db,
                model,
                model,
                f"{len(plans) + 1:03}",
                desk.configuration(None) | lists,
            )
        self.plans = [*plans, self.plan]
        self.artifact = folder / f"{self.plan['id']}.json"
        self.artifact.write_bytes(prepared_artifact(*self.plans))
        self.binding = folder / f"{self.plan['id']}.binding.json"
        self.binding.write_text(json.dumps(raw_binding(bundle)))

    def shown(self) -> list[str]:
        digest = sha256(self.artifact.read_bytes()).hexdigest()
        return ["--prepared-migration", str(self.artifact), "--artifact-sha256", digest]

    def apply(self, approved: str | None = None) -> list[str]:
        binding = sha256(self.binding.read_bytes()).hexdigest()
        options = [*self.shown(), "--binding", str(self.binding)]
        options += ["--binding-sha256", binding, "--expected-head", self.head]
        return [*options, "--approve-digest", approved or self.plan["digest"]]


def record(desk: Desk) -> dict[str, Any]:
    with desk.operator() as db:
        return read_installation(db)


@pytest.mark.usefixtures("migration_runtime")
async def test_the_operator_changes_the_lists_of_an_installation(
    desk: Desk,
    model: Path,
    tmp_path: Path,
    migrate: Command,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk.install_prepared(model, NAMES)
    _, first = compile_model(model, desk.configuration(NAMES))
    running = desk.tables(model)
    await running.open()
    assert await desk.titles(running) == []
    platform_changes(desk)
    with desk.operator() as db, pytest.raises(CatalogError):
        plan_upgrade(db, model, model, "002")

    change = Change(desk, model, tmp_path, [first], WIDER)
    assert migrate("--plan", *change.shown()) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown == {
        "digest": change.plan["digest"],
        "head": change.head,
        "tolerated": ADDED,
    }

    # Nothing changes without the exact approval, or when the record cannot be written.
    before = record(desk)
    assert migrate(*change.apply("0" * 64)) == 2
    assert "approval-digest-mismatch" in capsys.readouterr().out
    with monkeypatch.context() as broken:
        broken.setattr(_prepared_tables, "store", lambda *_, **__: {}["absent"])
        assert migrate(*change.apply()) == 2
    assert record(desk) == before
    capsys.readouterr()

    assert migrate(*change.apply()) == 0
    head = json.loads(capsys.readouterr().out)["head"]
    after = record(desk)
    assert after["reference"]["headDigest"] == head != change.head
    assert after["bundle"]["configuration"] == desk.configuration(None) | WIDER
    assert (
        after["binding"]["nativeLifecycle"]["deploymentDigest"]
        == (after["bundle"]["bundleDigest"])
    )
    assert {k: after[k] for k in ("people", "installationSettings")} == {
        k: before[k] for k in ("people", "installationSettings")
    }
    # The same command again needs the committed head, as any upgrade does.
    assert migrate(*change.apply()) == 2
    assert migrate(*change.apply(), "--expected-replay-head", head) == 0
    capsys.readouterr()

    # A host that was running holds the old reference; a new one opens on the new record.
    stale = await desk.call(running, "list")
    assert stale.status == "unavailable"
    await running.aclose()
    tables = desk.tables(model)
    await tables.open()
    assert await desk.titles(tables) == []
    await tables.aclose()


@pytest.mark.usefixtures("migration_runtime")
def test_a_name_is_removed_only_when_the_platform_dropped_it(
    desk: Desk,
    model: Path,
    tmp_path: Path,
    migrate: Command,
    capsys: pytest.CaptureFixture[str],
) -> None:
    desk.platform("CREATE EXTENSION vector")
    less = {"toleratedFunctions": NAMES}
    installed = {**less, "toleratedExtensions": ["vector"]}
    bundle, first = compile_model(model, desk.configuration(None) | installed)
    desk.install_bundle(bundle, first)
    removal = Change(desk, model, tmp_path, [first], less)
    assert migrate("--plan", *removal.shown()) == 0
    assert json.loads(capsys.readouterr().out)["tolerated"] == {
        "toleratedExtensions": {"add": [], "remove": ["vector"]}
    }
    assert migrate(*removal.apply()) == 2
    assert "external-authority-present" in capsys.readouterr().out
    desk.platform("DROP EXTENSION vector")
    assert migrate(*removal.apply()) == 0
    assert record(desk)["bundle"]["configuration"] == desk.configuration(None) | less


async def test_a_source_plan_changes_the_lists_and_nothing_else(
    desk: Desk, tmp_path: Path, migrate: Command, capsys: pytest.CaptureFixture[str]
) -> None:
    desk.install(NAMES)
    platform_changes(desk)
    configuration = desk.configuration(None) | WIDER
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"model": str(MODEL), "configuration": configuration}))
    given = ["--config", str(config), "--previous-model", str(MODEL)]
    assert migrate("--plan", *given, "--migration-id", "002") == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["tolerated"] == ADDED

    other = tmp_path / "other.umf.json"
    document = json.loads(MODEL.read_text())
    document["modules"][0]["extensions"]["umf.tables"]["seedSets"] = []
    other.write_text(json.dumps(document))
    with desk.operator() as db:
        with pytest.raises(ValueError, match="only the tolerated lists"):
            renamed = {**configuration, "batchRole": "approval_other"}
            plan_upgrade(db, MODEL, MODEL, "002", renamed)
        with pytest.raises(ValueError, match="migration refused"):
            plan_upgrade(db, MODEL, other, "002", configuration)
        plan, new, head = plan_upgrade(db, MODEL, MODEL, "002", configuration)
        assert (plan["digest"], head) == (shown["digest"], shown["head"])
        done = apply_upgrade(db, plan, new, plan["digest"], head, APP)
    assert done["reference"]["generation"] == 2
    assert tolerated_change(done["bundle"]["configuration"], configuration) == {}
    tables = desk.tables()
    await tables.open()
    assert await desk.titles(tables) == []
    await tables.aclose()


__all__ = ["desk", "lakebase_fake", "migration_runtime"]
