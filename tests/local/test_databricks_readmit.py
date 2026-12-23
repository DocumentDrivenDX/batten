"""`batten-databricks readmit` from two approved deployments to a hosted database (SD-024)."""

from __future__ import annotations

import argparse
import json
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._data_commands import provision_command
from batten.hosting.databricks._environment import admit
from batten.hosting.databricks._readmit_cli import installed_release, readmit_command
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from prepare_databricks_app import prepare
from release_fixture import CAPABILITIES, release
from test_databricks_jobs_deployment import identities

pytestmark = pytest.mark.integration
PLAIN: dict[str, object] = {"audit": {}}
"""The same application, tables and rows, before it declares entitlements."""


class Operator:
    """An operator with a provisioning login and the approved documents of each release."""

    def __init__(self, root: Path, dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.dsn, self.patch = root, dsn, monkeypatch
        monkeypatch.setenv("BATTEN_PROVISION_DATABASE_URL", dsn)
        monkeypatch.setenv("BATTEN_POSTGRES_RESOURCE", "postgres:example/app")

    def packages(self, installed: str) -> None:
        self.patch.setattr(_deployment, "version", lambda _name: installed)

    def release(
        self, name: str, capabilities: object = PLAIN
    ) -> tuple[Path, Path, str]:
        folder = self.root / name
        folder.mkdir()
        archive, _, worker = release(folder, capabilities)
        for page in ("app.js", "app.css"):
            (folder / page).write_text("")
        (folder / "worker.mjs").write_bytes(worker)
        people = folder / "people.json"
        people.write_text(json.dumps(identities(service=False)))
        approval = prepare(archive, folder, people, "postgres:example/app", None, None)
        return archive, folder, approval

    def approve(self, release: tuple[Path, Path, str]) -> list[str]:
        self.patch.setenv("BATTEN_ENVIRONMENT_SHA256", release[2])
        return [str(release[0]), str(release[1])]

    def provision(self, release: tuple[Path, Path, str]) -> None:
        self.approve(release)
        provision_command(
            admit(release[0], release[1]),
            argparse.Namespace(
                provision=APP,
                check=False,
                adopt_roles=False,
                seed_fixtures=False,
                create_login_role=None,
            ),
        )

    def batch(self) -> bool:
        with psycopg.connect(self.dsn) as db:
            return db.execute(
                "SELECT pg_has_role(%s, 'batten_guard_batch', 'MEMBER')", (APP,)
            ).fetchone() == (True,)

    def readmit(self, release: tuple[Path, Path, str], *more: str) -> int:
        return readmit_command([*self.approve(release), "--login", APP, *more], admit)


@pytest.fixture
def operator(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[Operator]:
    with lakebase_fake.database() as name:
        found = Operator(tmp_path, lakebase_fake.provisioning_dsn(name), monkeypatch)
        found.packages("0.1.0")
        yield found


def test_a_release_starts_and_stops_declaring_entitlements(
    operator: Operator, capsys: pytest.CaptureFixture[str]
) -> None:
    """Its entitlement record and the policy for the batch role were installed before, so the
    plan is the same and only the runtime login's rights change."""
    old, new = operator.release("old"), operator.release("new", CAPABILITIES)
    operator.provision(old)
    capsys.readouterr()

    def answer(*more: str) -> dict[str, object]:
        assert operator.readmit(*pinned, *more) == 0
        return json.loads(capsys.readouterr().out)

    pinned = (new,)
    assert answer("--check")["check"] is True
    assert (answer()["status"], operator.batch()) == ("readmitted", True)
    assert operator.readmit(old, "--withdraw") == 2
    assert capsys.readouterr().err.startswith("readmit refused: not_admitted: ")
    pinned = (old,)
    assert (answer()["left_over"], operator.batch()) == (["entitlements"], True)
    assert answer("--withdraw")["withdrawn"] == ["entitlements"]
    assert not operator.batch()


def test_an_older_pin_is_adopted_after_batten_itself_was_upgraded(
    operator: Operator, capsys: pytest.CaptureFixture[str]
) -> None:
    """The installed deployment's host document pins the packages it was built with, so it can
    no longer be admitted, and its approved chain is still enough to know its tables."""
    old = operator.release("old")
    operator.provision(old)
    with psycopg.connect(operator.dsn) as db:
        db.execute("ALTER TABLE batten_guard.installation DROP COLUMN tables_digest")
    operator.packages("0.2.0")
    new = operator.release("new", CAPABILITIES)
    capsys.readouterr()
    assert operator.readmit(new) == 2
    assert "no_table_digest" in capsys.readouterr().err
    assert operator.readmit(old) == 2
    assert "unsupported Databricks host profile" in capsys.readouterr().err
    given = ("--installed", str(old[0]), str(old[1]))
    assert operator.readmit(new, *given, "0" * 64) == 2
    assert "approval digest differs" in capsys.readouterr().err
    assert operator.readmit(new, *given, old[2]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "readmitted"


def test_a_deployment_that_serves_umf_tables_is_refused(
    operator: Operator, capsys: pytest.CaptureFixture[str]
) -> None:
    release = operator.release("old")

    def serves_tables(_bundle: Path, _deployment: Path) -> Any:
        return SimpleNamespace(data=SimpleNamespace(tables=True))

    given = [*operator.approve(release), "--login", APP]
    assert readmit_command(given, serves_tables) == 2
    assert "not_prepared" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name", ["postgres-install.json", "application.umf.json", "environment.umf.json"]
)
def test_an_installed_document_that_was_changed_is_refused(
    operator: Operator, name: str
) -> None:
    archive, directory, approval = operator.release("old")
    installed_release(archive, directory, approval)
    path = directory / name
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="differ"):
        installed_release(archive, directory, approval)


__all__ = ["lakebase_fake"]
