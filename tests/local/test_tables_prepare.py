from __future__ import annotations

import json
from hashlib import sha256
from itertools import pairwise
from pathlib import Path

import pytest
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._data_commands import data_commands
from batten.hosting.databricks._environment import admit
from batten.umf_postgres.local.tables import prepare_install, prepare_upgrade
from table_deployment import (
    AUTHORIZATION,
    CONFIGURATION,
    MODEL,
    RESOURCE,
    bundle,
    table_deployment,
    unseeded,
    with_text_column,
)


class Operator:
    def __init__(self, folder: Path, patch: pytest.MonkeyPatch, source: bytes | None):
        patch.setattr(_deployment, "installed", _deployment.locked)
        for name in ("BATTEN_PROVISION_DATABASE_URL", "BATTEN_PROVISION_USER"):
            patch.delenv(name, raising=False)
        self.release = folder / "release"
        _, self.bundle, approval = table_deployment(self.release, source=source)
        patch.setenv("BATTEN_ENVIRONMENT_SHA256", approval)
        patch.setenv("BATTEN_POSTGRES_RESOURCE", RESOURCE)
        self.configuration = folder / "configuration.json"
        self.configuration.write_text(json.dumps(CONFIGURATION))
        self.migration, self.binding = folder / "m.json", folder / "b.json"

    def run(self, command: str, *more: str) -> int:
        argv = [str(self.bundle), str(self.release), *more]
        code: int = data_commands(admit, admit)[command](argv)
        return code

    def prepare(self, *more: str) -> int:
        return self.run(
            "tables-prepare",
            f"--configuration={self.configuration}",
            f"--prepared-migration={self.migration}",
            f"--binding={self.binding}",
            *more,
        )


@pytest.fixture
def operator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Operator:
    return Operator(tmp_path, monkeypatch, unseeded())


def test_it_prints_the_digests_of_the_files_it_wrote(
    operator: Operator, capsys: pytest.CaptureFixture[str]
) -> None:
    named = {**CONFIGURATION, "toleratedFunctions": ["public.grant_example()"]}
    operator.configuration.write_text(json.dumps(named))
    capsys.readouterr()
    assert operator.prepare() == 0
    migration = operator.migration.read_bytes()
    (plan,) = json.loads(migration)["plans"]
    assert json.loads(capsys.readouterr().out) == {
        "artifact-sha256": sha256(migration).hexdigest(),
        "binding-sha256": sha256(operator.binding.read_bytes()).hexdigest(),
        "approve-digest": plan["digest"],
    }
    assert plan["next"]["configuration"] == named
    assert plan["next"]["source"]["utf8"].encode() == unseeded()


def test_a_seed_set_is_named_and_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    operator = Operator(tmp_path, monkeypatch, None)
    capsys.readouterr()
    assert operator.prepare() == 2
    said = capsys.readouterr().out
    assert said.startswith("tables-prepare refused: the model has seed rows")
    assert ": reviewers. Prepare it from a model without seed sets" in said
    assert not operator.migration.exists() and not operator.binding.exists()


@pytest.mark.parametrize("taken", ["migration", "binding"])
def test_an_existing_file_is_kept_and_nothing_else_is_left(
    operator: Operator, taken: str, capsys: pytest.CaptureFixture[str]
) -> None:
    existing: Path = getattr(operator, taken)
    existing.write_text("reviewed")
    assert operator.prepare() == 2
    assert "File exists" in capsys.readouterr().out
    assert existing.read_text() == "reviewed"
    assert operator.migration.exists() + operator.binding.exists() == 1


def test_one_path_for_both_files_is_refused(
    operator: Operator, capsys: pytest.CaptureFixture[str]
) -> None:
    operator.binding = operator.migration
    assert operator.prepare() == 2
    assert "need a file each" in capsys.readouterr().out
    assert not operator.migration.exists()


def test_a_bundle_that_is_not_the_approved_one_is_refused(
    operator: Operator, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle(
        operator.bundle,
        {**AUTHORIZATION, "edit_request": {"kind": "roles", "roles": ["member"]}},
        unseeded(),
    )
    assert operator.prepare() == 2
    assert "pins differ" in capsys.readouterr().out
    assert not operator.migration.exists()


@pytest.mark.parametrize(
    "name", ["BATTEN_ENVIRONMENT_SHA256", "BATTEN_POSTGRES_RESOURCE"]
)
def test_admission_needs_both_variables(
    operator: Operator,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(name)
    assert operator.prepare() == 2
    assert f"tables-prepare refused: '{name}'" in capsys.readouterr().out


def test_a_configuration_umf_does_not_accept_is_refused(
    operator: Operator, capsys: pytest.CaptureFixture[str]
) -> None:
    operator.configuration.write_text(json.dumps({**CONFIGURATION, "unknown": True}))
    assert operator.prepare() == 2
    assert "compilation refused" in capsys.readouterr().out
    assert not operator.migration.exists()


def test_the_compilers_reason_is_printed_with_the_refusal(
    operator: Operator, capsys: pytest.CaptureFixture[str]
) -> None:
    operator.configuration.write_text(
        json.dumps({**CONFIGURATION, "toleratedFunctions": []})
    )
    assert operator.prepare() == 2
    said = capsys.readouterr().out
    assert "compilation refused" in said
    assert "TABLE_DEPLOYMENT_UNSUPPORTED" in said
    assert "/configuration/toleratedFunctions" in said
    assert "Expected a nonempty, strictly ascending array" in said


class Upgrade(Operator):
    def __init__(
        self, folder: Path, patch: pytest.MonkeyPatch, source: bytes, *earlier: bytes
    ):
        folder.mkdir()
        self.model, self.installed = folder / "old.umf.json", folder / "old.json"
        self.model.write_bytes(earlier[-1])
        migration, _, _ = prepare_install(earlier[0], CONFIGURATION)
        for n, (old, new) in enumerate(pairwise(earlier), 2):
            migration, _, _ = prepare_upgrade(
                new, CONFIGURATION, old, migration, f"00{n}"
            )
        self.installed.write_bytes(migration)
        super().__init__(folder, patch, source)
        self.options = {
            "--previous-model": str(self.model),
            "--previous-migration": str(self.installed),
            "--migration-id": f"00{len(earlier) + 1}",
        }

    def upgrade(self) -> int:
        return self.prepare(*(f"{k}={v}" for k, v in self.options.items()))


ONE = unseeded()
TWO = with_text_column(ONE, "note")
THREE = with_text_column(TWO, "remark")


def test_an_upgrade_adds_to_the_migrations_already_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    operator = Upgrade(tmp_path / "op", monkeypatch, THREE, ONE, TWO)
    capsys.readouterr()
    assert operator.upgrade() == 0
    migration = operator.migration.read_bytes()
    plans = json.loads(migration)["plans"]
    assert plans[:2] == json.loads(operator.installed.read_bytes())["plans"]
    assert [plan["id"] for plan in plans] == ["001", "002", "003"]
    assert json.loads(capsys.readouterr().out) == {
        "artifact-sha256": sha256(migration).hexdigest(),
        "binding-sha256": sha256(operator.binding.read_bytes()).hexdigest(),
        "approve-digest": plans[-1]["digest"],
    }
    assert json.loads(operator.binding.read_bytes())["modelJson"].encode() == THREE


def test_a_change_of_the_tolerated_lists_is_built_for_the_same_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    operator = Upgrade(tmp_path / "op", monkeypatch, TWO, ONE, TWO)
    named = {**CONFIGURATION, "toleratedExtensions": ["vector"]}
    operator.configuration.write_text(json.dumps(named))
    assert operator.upgrade() == 0
    *_, before, change = json.loads(operator.migration.read_bytes())["plans"]
    assert change["predecessor"] == {"id": "002", "digest": before["digest"]}
    assert change["next"]["configuration"] == named
    assert change["next"]["source"] == before["next"]["source"]
    assert change["steps"] == []


def seeded(source: bytes) -> bytes:
    document = json.loads(source)
    tables = document["modules"][0]["extensions"]["umf.tables"]
    original = json.loads(MODEL.read_bytes())["modules"][0]["extensions"]["umf.tables"]
    tables["seedSets"] = original["seedSets"]
    return json.dumps(document).encode()


def moved(source: bytes) -> bytes:
    document = json.loads(source)
    elements = document["modules"][0]["elements"]
    elements.insert(0, elements.pop())
    return json.dumps(document).encode()


@pytest.mark.parametrize(
    ("source", "said"),
    [
        (seeded(TWO), "the model has seed rows"),
        (moved(TWO), "Existing logical elements must remain exact"),
        (ONE, "An unchanged bundle does not create a new migration"),
    ],
)
def test_an_upgrade_to_this_model_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: bytes,
    said: str,
) -> None:
    operator = Upgrade(tmp_path / "op", monkeypatch, source, ONE)
    capsys.readouterr()
    assert operator.upgrade() == 2
    printed = capsys.readouterr().out
    assert printed.startswith("tables-prepare refused: ") and said in printed
    assert not operator.migration.exists() and not operator.binding.exists()


def test_an_upgrade_from_something_else_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    operator = Upgrade(tmp_path / "op", monkeypatch, THREE, ONE, TWO)

    def refused() -> str:
        capsys.readouterr()
        assert operator.upgrade() == 2
        assert not operator.migration.exists() and not operator.binding.exists()
        return capsys.readouterr().out

    given = dict(operator.options)
    for missing in given:
        operator.options = {k: v for k, v in given.items() if k != missing}
        assert "an upgrade needs --previous-model, --previous-migration" in refused()
    operator.options = {**given, "--migration-id": "001"}
    assert "migration artifact chain differs" in refused()
    operator.options = given
    operator.model.write_bytes(ONE)
    assert "does not end at the previous model" in refused()
    operator.model.write_bytes(TWO)
    operator.configuration.write_text(
        json.dumps({**CONFIGURATION, "ownerRole": "another_owner"})
    )
    assert "only the tolerated lists" in refused()
    named = {**CONFIGURATION, "toleratedExtensions": ["vector"]}
    operator.configuration.write_text(json.dumps(named))
    assert "changes the model or the tolerated lists, not both" in refused()
    operator.configuration.write_text(json.dumps(CONFIGURATION))
    operator.installed.write_text('{"plans": []}')
    assert refused().startswith("tables-prepare refused: ")
