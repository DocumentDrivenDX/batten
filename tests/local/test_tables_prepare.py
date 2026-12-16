"""`tables-prepare`, up to the database: what it refuses and what it leaves behind."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._data_commands import data_commands
from batten.hosting.databricks._environment import admit
from table_deployment import (
    AUTHORIZATION,
    CONFIGURATION,
    RESOURCE,
    bundle,
    table_deployment,
    unseeded,
)


class Operator:
    """An operator's folder, with the admitted release and nothing that reaches a database."""

    def __init__(self, folder: Path, patch: pytest.MonkeyPatch, source: bytes | None):
        patch.setattr(_deployment, "version", lambda _name: "0.1.0")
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
        code: int = data_commands(admit)[command](argv)
        return code

    def prepare(self) -> int:
        return self.run(
            "tables-prepare",
            f"--configuration={self.configuration}",
            f"--prepared-migration={self.migration}",
            f"--binding={self.binding}",
        )


@pytest.fixture
def operator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Operator:
    return Operator(tmp_path, monkeypatch, unseeded())


def test_it_prints_the_digests_of_the_files_it_wrote(
    operator: Operator, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert operator.prepare() == 0
    migration = operator.migration.read_bytes()
    (plan,) = json.loads(migration)["plans"]
    assert json.loads(capsys.readouterr().out) == {
        "artifact-sha256": sha256(migration).hexdigest(),
        "binding-sha256": sha256(operator.binding.read_bytes()).hexdigest(),
        "approve-digest": plan["digest"],
    }
    assert plan["next"]["configuration"] == CONFIGURATION
    assert plan["next"]["source"]["utf8"].encode() == unseeded()


def test_both_commands_refuse_seed_sets_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    operator = Operator(tmp_path, monkeypatch, None)
    capsys.readouterr()
    assert operator.prepare() == 2
    absent = ["--login", "app", "--install", "--prepared-migration", "absent.json"]
    assert operator.run("tables-migrate", *absent) == 2
    said = (
        "refused: the model declares seed sets (reviewers), which a prepared installation "
        "cannot load; release the model without seed sets, then load the rows through the "
        "application's operations\n"
    )
    assert capsys.readouterr().out == f"tables-prepare {said}tables-migrate {said}"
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
