"""Lakebase's own three functions, recreated on local PostgreSQL. Every role can execute them, so
UMF refuses to install tables until the operator's configuration names each one. The names are part
of the installed bundle, so an upgrade is checked against the same list."""

from __future__ import annotations

import json
import os
import sys
import uuid
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest
from approval_desk.cli import application
from approval_desk.operations import ApprovalOperations
from batten.asgi import LocalIdentities
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import _data_commands
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.hosted_tables import HostedTables, read_installation
from batten.umf_postgres.local._deployment import compile_model, raw_binding
from batten.umf_postgres.local.tables import (
    apply_upgrade,
    install_prepared_tables,
    install_tables,
    plan_upgrade,
)
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from pgsupport import q
from umf_access.lifecycle import prepared
from umf_access.lifecycle.catalog import CatalogError

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
NAMES = [
    "public.grant_all_on_new_sequences()",
    "public.grant_select_on_new_objects()",
    "public.grant_usage_on_new_schema()",
]


def prepared_artifact(*plans: dict[str, Any]) -> bytes:
    return json.dumps({
        "version": "umf.prepared-table-migrations/2",
        "issuer": "umf-access-build",
        "buildVersion": "fabricated",
        "target": {"profile": "postgresql18", "major": 18},
        "plans": plans,
    }).encode()


class Desk:
    """One database that already holds the platform's functions, and the approval desk's
    install settings for it."""

    def __init__(self, fake: LakebaseFake, database: str, folder: Path) -> None:
        self.fake, self.database = fake, database
        assets = folder / "assets"
        assets.mkdir()
        (assets / "index.html").write_text("<h1>app</h1>")
        self.app = application(MODEL, assets)
        self.identities = LocalIdentities(
            self.app.people, max_sessions=8, ttl_seconds=600.0
        )
        for number, name in enumerate(NAMES):
            self.platform(
                f"CREATE FUNCTION {name} RETURNS event_trigger LANGUAGE plpgsql"
                " SECURITY DEFINER AS 'BEGIN NULL; END'"
            )
            self.platform(
                f"CREATE EVENT TRIGGER platform_{number} ON ddl_command_end"
                f" EXECUTE FUNCTION {name}"
            )

    def platform(self, statement: str) -> None:
        with psycopg.connect(
            self.fake.admin + f" dbname={self.database}", autocommit=True
        ) as db:
            db.execute(q(statement))

    def configuration(self, named: list[str] | None) -> dict[str, Any]:
        more = {} if named is None else {"toleratedFunctions": named}
        return {**self.app.database, **more}

    @contextmanager
    def operator(self) -> Generator[psycopg.Connection[Any]]:
        with psycopg.connect(
            self.fake.provisioning_dsn(self.database), autocommit=True
        ) as db:
            yield db

    def install(self, named: list[str] | None) -> None:
        with self.operator() as db:
            install_tables(
                db,
                MODEL,
                self.configuration(named),
                self.app.native_people,
                self.app.memberships,
                APP,
            )

    def install_prepared(self, model: Path, named: list[str] | None) -> None:
        """What `tables-migrate --install` does with the artifact an operator approved."""
        self.install_bundle(*compile_model(model, self.configuration(named)))

    def install_bundle(self, bundle: dict[str, Any], plan: dict[str, Any]) -> None:
        artifact = prepared_artifact(plan)
        with self.operator() as db:
            install_prepared_tables(
                db,
                artifact,
                raw_binding(bundle),
                artifact_digest=sha256(artifact).hexdigest(),
                approved=plan["digest"],
                login=APP,
                people=self.app.native_people,
                memberships=self.app.memberships,
            )

    def tables(self, model: Path = MODEL) -> HostedTables:
        credentials = self.fake.credentials()
        hosted = HostedConnection(
            self.fake.conninfo(self.database, APP),
            credentials.password_sync,
            credentials.invalidate,
        )
        return HostedTables(hosted, model, self.identities, os.urandom(64))

    async def call(
        self, tables: HostedTables, operation: str, **inputs: object
    ) -> OperationOutcome:
        actor = self.identities.resolve(self.identities.login("alex") or "")
        assert actor is not None
        operations = ApprovalOperations(
            tables.provider, {r: s for s, r in self.app.native_people.items()}
        )
        key = uuid.uuid4().hex if operation == "submit" else None
        return await operations.invoke(
            OperationCall(operation, inputs, actor, key, "invoke")
        )

    async def titles(self, tables: HostedTables) -> list[str]:
        outcome = await self.call(tables, "list")
        assert outcome.status == "succeeded", outcome
        rows = cast("list[dict[str, str]]", outcome.result["rows"])
        return [row["title"] for row in rows]


@pytest.fixture
def desk(lakebase_fake: LakebaseFake, tmp_path: Path) -> Iterator[Desk]:
    with lakebase_fake.database() as database:
        yield Desk(lakebase_fake, database, tmp_path)


@pytest.fixture
def migration_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """The wheel UMF attaches to its release is built from this module of `umf-access`."""
    monkeypatch.setitem(sys.modules, "umf_migration_runtime", prepared)


async def test_named_functions_pass_the_install_and_an_upgrade(
    desk: Desk, tmp_path: Path
) -> None:
    desk.install(NAMES)
    tables = desk.tables()
    await tables.open()
    assert (await desk.call(tables, "submit", title="laptop")).status == "succeeded"
    assert await desk.titles(tables) == ["laptop"]
    await tables.aclose()

    document = json.loads(MODEL.read_text())
    table = document["modules"][0]["extensions"]["umf.tables"]["tables"][0]
    table["indexes"] = [
        {
            "id": "by_state",
            "name": "requests_by_state",
            "unique": False,
            "fields": [table["columns"][3]["field"]],
            "include": [],
        }
    ]
    upgraded = tmp_path / "next.umf.json"
    upgraded.write_text(json.dumps(document))
    with desk.operator() as db:
        plan, new, head = plan_upgrade(db, MODEL, upgraded, "002")
        done = apply_upgrade(db, plan, new, plan["digest"], head, APP)
    assert done["bundle"]["configuration"]["toleratedFunctions"] == NAMES
    tables = desk.tables(upgraded)
    await tables.open()
    assert await desk.titles(tables) == ["laptop"]

    # A function nobody named, added later: the next upgrade is refused. A start and a call
    # do not look at functions, so the application goes on.
    desk.platform(
        "CREATE FUNCTION public.another() RETURNS integer LANGUAGE sql AS 'SELECT 1'"
    )
    with (
        desk.operator() as db,
        pytest.raises(CatalogError, match="external-authority-present"),
    ):
        plan_upgrade(db, upgraded, MODEL, "003")
    assert await desk.titles(tables) == ["laptop"]
    await tables.aclose()


@pytest.mark.parametrize("named", [None, NAMES[:2]])
def test_a_function_that_is_not_named_refuses_the_install(
    desk: Desk, named: list[str] | None
) -> None:
    with pytest.raises(CatalogError, match="external-authority-present"):
        desk.install(named)


@pytest.mark.parametrize(
    "named",
    [
        [],
        ["public.*"],
        ["public.grant_usage_on_new_schema"],
        [*reversed(NAMES)],
        [*NAMES, NAMES[-1]],
    ],
    ids=["empty", "pattern", "no-arguments", "unordered", "repeated"],
)
def test_only_exact_names_are_accepted(desk: Desk, named: list[str]) -> None:
    with pytest.raises(ValueError, match="compilation refused"):
        desk.install(named)


def test_a_name_without_a_function_refuses_the_install(desk: Desk) -> None:
    with pytest.raises(CatalogError, match="tolerated-function-invalid"):
        desk.install([*NAMES, "public.no_such_function()"])


@pytest.mark.usefixtures("migration_runtime")
async def test_a_prepared_install_carries_the_names(desk: Desk, tmp_path: Path) -> None:
    # UMF's prepared path refuses a model with seed rows, and the desk's has one.
    document = json.loads(MODEL.read_text())
    document["modules"][0]["extensions"]["umf.tables"]["seedSets"] = []
    model = tmp_path / "unseeded.umf.json"
    model.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="external-authority-present"):
        desk.install_prepared(model, None)
    desk.install_prepared(model, NAMES)
    tables = desk.tables(model)
    await tables.open()
    assert await desk.titles(tables) == []
    await tables.aclose()


def digested(body: dict[str, Any], key: str) -> dict[str, Any]:
    """The body with its digest, as UMF writes it for such JSON."""
    body = {name: value for name, value in body.items() if name != key}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {**body, key: sha256(text.encode()).hexdigest()}


@pytest.mark.usefixtures("migration_runtime")
@pytest.mark.parametrize("changed", ["the next bundle", "every bundle"])
def test_a_prepared_upgrade_with_another_list_is_refused(
    desk: Desk,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changed: str,
) -> None:
    """An ordinary upgrade whose digests are all right, but whose list is not the installed
    one: only in the step to apply, or in the history it claims too."""
    document = json.loads(MODEL.read_text())
    document["modules"][0]["extensions"]["umf.tables"]["seedSets"] = []
    model = tmp_path / "unseeded.umf.json"
    model.write_text(json.dumps(document))
    desk.install_prepared(model, NAMES)
    other = desk.configuration(NAMES[:2])
    _, first = compile_model(
        model, other if changed == "every bundle" else desk.configuration(NAMES)
    )
    bundle, plan = compile_model(model, other)
    second = digested(
        {
            **plan,
            "id": "002",
            "predecessor": {"id": first["id"], "digest": first["digest"]},
            "previous": first["next"],
            "fromBundleDigest": first["toBundleDigest"],
        },
        "digest",
    )
    # The digests are UMF's own, so nothing but the list is wrong.
    assert digested(plan, "digest") == plan
    with desk.operator() as db:
        before = read_installation(db)
    files = {
        "--prepared-migration": ("--artifact-sha256", prepared_artifact(first, second)),
        "--binding": ("--binding-sha256", json.dumps(raw_binding(bundle)).encode()),
    }
    argv = ["bundle", "deployment", "--login", APP]
    for option, (pin, content) in files.items():
        path = tmp_path / option.strip("-")
        path.write_bytes(content)
        argv += [option, str(path), pin, sha256(content).hexdigest()]
    dsn = desk.fake.provisioning_dsn(desk.database)
    monkeypatch.setattr(_data_commands, "provisioning_dsn", lambda _: dsn)
    admitted: Any = SimpleNamespace(data=SimpleNamespace(tables=True))
    reason = {
        "the next bundle": "migration-artifact-refused",
        "every bundle": "differs from the installed head",
    }[changed]
    apply = ["--approve-digest", second["digest"]]
    apply += ["--expected-head", before["reference"]["headDigest"]]
    for options in ([*argv[:8], "--plan"], [*argv, *apply]):
        assert _data_commands.tables_command(options, lambda *_: admitted) == 2
        assert reason in capsys.readouterr().out
    with desk.operator() as db:
        assert read_installation(db) == before


@pytest.mark.usefixtures("migration_runtime")
def test_the_command_names_the_seed_set_before_it_connects(
    desk: Desk,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bundle, plan = compile_model(MODEL, desk.configuration(NAMES))
    roles = {"people": desk.app.native_people, "memberships": desk.app.memberships}
    argv = ["bundle", "deployment", "--login", APP, "--install"]
    for option, pin, content in (
        ("--prepared-migration", "--artifact-sha256", prepared_artifact(plan)),
        ("--binding", "--binding-sha256", json.dumps(raw_binding(bundle)).encode()),
        ("--config", "--config-sha256", json.dumps(roles).encode()),
    ):
        path = tmp_path / option.strip("-")
        path.write_bytes(content)
        argv += [option, str(path), pin, sha256(content).hexdigest()]
    admitted: Any = SimpleNamespace(data=SimpleNamespace(tables=True))
    monkeypatch.setattr(_data_commands, "provisioning_dsn", lambda _: pytest.fail())
    argv += ["--approve-digest", plan["digest"]]
    assert _data_commands.tables_command(argv, lambda *_: admitted) == 2
    said = capsys.readouterr().out
    assert said.startswith("tables-migrate refused: the model has seed rows")
    assert ": reviewers. Prepare it from a model without seed sets" in said


__all__ = ["lakebase_fake"]
