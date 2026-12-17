"""The guide's order of commands for a database whose platform owns pgvector's functions and
grants its own roles rights on every new object, as Lakebase does. Local PostgreSQL only."""

from __future__ import annotations

import asyncio
import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks import __main__ as command
from batten.hosting.databricks import _data_commands
from batten.hosting.databricks._relational import HOSTED, DataBinding
from batten.hosting.databricks._stores_binding import StoresPlan
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP
from test_tolerated_change import model
from test_tolerated_functions import NAMES, Desk, desk, migration_runtime

pytestmark = pytest.mark.integration
ADMIN, GATEWAY, READER = "platform_admin", "platform_gateway", "platform_reader_16408"
GRANTS = {
    NAMES[0]: f"GRANT ALL ON ALL SEQUENCES IN SCHEMA %1$I TO {ADMIN}",
    NAMES[1]: f"GRANT SELECT ON ALL TABLES IN SCHEMA %1$I TO {GATEWAY}, {READER};"
    f" GRANT ALL ON ALL TABLES IN SCHEMA %1$I TO {ADMIN} WITH GRANT OPTION",
    NAMES[2]: f"GRANT USAGE ON SCHEMA %1$I TO {GATEWAY}, {READER}",
}


def imitate_the_platform(desk: Desk) -> None:
    for role in (ADMIN, GATEWAY, READER):
        desk.platform(
            f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN;"
            " EXCEPTION WHEN duplicate_object THEN NULL; END $$"
        )
    schema = desk.configuration(None)["schema"]
    for name, statements in GRANTS.items():
        desk.platform(
            f"CREATE OR REPLACE FUNCTION {name} RETURNS event_trigger LANGUAGE plpgsql"
            " SECURITY DEFINER AS $$ BEGIN"
            f" IF tg_tag LIKE 'CREATE%' AND to_regnamespace('{schema}') IS NOT NULL THEN"
            f" EXECUTE format('{statements}', '{schema}'); END IF; END $$"
        )
    # The platform installs the extension's functions, whoever asks for the extension.
    desk.platform("CREATE EXTENSION vector")
    desk.platform("GRANT ALL ON SCHEMA public TO batten_provisioner")


async def used(desk: Desk, model: Path) -> list[str]:
    tables = desk.tables(model)
    await tables.open()
    assert (await desk.call(tables, "submit", title="laptop")).status == "succeeded"
    titles = await desk.titles(tables)
    await tables.aclose()
    return titles


@pytest.mark.usefixtures("migration_runtime")
def test_the_documented_order_installs_tables_beside_pgvector(
    desk: Desk,
    model: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    imitate_the_platform(desk)
    target: Any = SimpleNamespace(
        stores=StoresPlan("batten_store", ("vector",)),
        data=DataBinding(HOSTED),
        artifact=SimpleNamespace(id="example.app"),
        source=model.read_bytes(),
    )
    dsn = desk.fake.provisioning_dsn(desk.database)
    monkeypatch.setenv("BATTEN_PROVISION_DATABASE_URL", dsn)
    monkeypatch.setattr(command, "admit", lambda *_: target)
    place = ["bundle", "deployment"]
    stores = [*place, "--login", APP, "--platform-extension", "vector"]

    def tables(*options: str) -> int:
        argv = [*place, "--login", APP, *options]
        return _data_commands.tables_command(argv, lambda *_: target)

    def prepare(folder: Path, lists: dict[str, list[str]]) -> list[str]:
        folder.mkdir()
        (folder / "c.json").write_text(json.dumps(desk.configuration(None) | lists))
        roles = {"people": desk.app.native_people, "memberships": desk.app.memberships}
        (folder / "roles.json").write_text(json.dumps(roles))
        files = [str(folder / name) for name in ("c.json", "m.json", "b.json")]
        names = ("--configuration", "--prepared-migration", "--binding")
        given = [part for pair in zip(names, files, strict=True) for part in pair]
        capsys.readouterr()
        assert _data_commands.prepare_command([*place, *given], lambda *_: target) == 0
        printed = json.loads(capsys.readouterr().out)
        pins = [part for name, pin in printed.items() for part in (f"--{name}", pin)]
        config = folder / "roles.json"
        pinned = sha256(config.read_bytes()).hexdigest()
        pins += ["--config", str(config), "--config-sha256", pinned]
        return ["--install", *given[2:], *pins]

    assert command.stores_migrate_command(stores) == 0
    lists = {
        "toleratedFunctions": NAMES,
        "toleratedGrantees": [ADMIN, GATEWAY, READER],
        "toleratedExtensions": ["vector"],
    }
    refused = {
        "toleratedFunctions": "external-authority-present",
        "toleratedGrantees": "privilege-mismatch",
        "toleratedExtensions": "external-authority-present",
    }
    for missing, reason in refused.items():
        fewer = {key: names for key, names in lists.items() if key != missing}
        assert tables(*prepare(tmp_path / missing, fewer)) == 2
        assert capsys.readouterr().out.strip() == f"tables-migrate refused: {reason}"
    assert tables(*prepare(tmp_path / "all", lists)) == 0
    assert tables("--grant-batch") == 0
    assert command.stores_migrate_command(stores) == 0

    assert asyncio.run(used(desk, model)) == ["laptop"]
    with psycopg.connect(desk.fake.admin + f" dbname={desk.database}") as db:
        schema = desk.configuration(None)["schema"]
        history = f"{schema}.umf_lifecycle_history"
        may = "SELECT has_table_privilege(%s, %s, %s)"
        assert db.execute(may, (ADMIN, history, "UPDATE")).fetchone() == (True,)
        assert db.execute(may, (READER, history, "SELECT")).fetchone() == (True,)


__all__ = ["desk", "lakebase_fake", "migration_runtime", "model"]
