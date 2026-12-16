"""The `app-data` binding of a deployed host: which providers are admitted, with which
settings, and how each connects. Fakes only; no database is reached."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from batten.hosting.databricks import _data_commands, _deployment
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._relational import (
    HOSTED,
    PREPARED,
    PREPARED_LAKEBASE,
    ConnectionBudget,
    DataBinding,
    connection_for,
    data_binding,
    provisioning_connection,
)
from batten.lakebase import LakebaseCredentials, LakebasePin
from prepare_databricks_app import prepare
from psycopg.conninfo import conninfo_to_dict
from table_deployment import table_deployment
from test_databricks_jobs_deployment import build, identities

PIN = LakebasePin("db.example.net", "appdb", "projects/p/branches/b/endpoints/e")
SETTINGS = {"endpoint": PIN.endpoint, "host": PIN.host, "database": PIN.database}
ENV = {
    "PGHOST": PIN.host,
    "PGDATABASE": PIN.database,
    "PGPORT": "5432",
    "PGUSER": "client-1",
    "DATABRICKS_CLIENT_ID": "client-1",
    "ENDPOINT_NAME": PIN.endpoint,
}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")
    monkeypatch.setattr(
        "prepare_databricks_app.compile_install_statements",
        lambda _command: ["SELECT 1"],
    )


def admitted(tmp_path: Path, data: DataBinding):
    if data.tables:
        return table_deployment(tmp_path, data)[0]
    archive, directory, _ = build(tmp_path, None, identities(service=False))
    approval = prepare(
        archive,
        directory,
        directory / "identities.json",
        "postgres:example/app",
        None,
        None,
        data,
    )
    return load(directory, archive, approval)


@pytest.mark.parametrize(
    "data",
    [
        DataBinding(),
        DataBinding(PREPARED_LAKEBASE, PIN),
        DataBinding(HOSTED),
        DataBinding(HOSTED, PIN),
    ],
)
def test_each_provider_is_admitted_with_its_exact_settings(
    tmp_path: Path, data: DataBinding
) -> None:
    deployment = admitted(tmp_path, data)
    assert deployment.data == data
    assert deployment.data.tables is (data.provider == HOSTED)


@pytest.mark.parametrize(
    ("provider", "settings"),
    [
        ("batten.postgres.other", {}),
        (PREPARED, {"endpoint": PIN.endpoint}),
        (PREPARED_LAKEBASE, {}),
        (PREPARED_LAKEBASE, {**SETTINGS, "tls": "require"}),
        (PREPARED_LAKEBASE, {**SETTINGS, "host": ""}),
        (HOSTED, {}),
        (HOSTED, {"connection": "socket"}),
        (HOSTED, {"connection": "lakebase", "host": PIN.host}),
        (HOSTED, {"connection": "lakebase", **SETTINGS, "tls": "require"}),
        (HOSTED, {"connection": "dsn", "tls": "require"}),
    ],
)
def test_anything_else_is_refused(provider: str, settings: object) -> None:
    with pytest.raises(ValueError, match="unsupported PostgreSQL binding"):
        data_binding(provider, settings)


def test_a_cohort_without_the_sdk_does_not_admit_lakebase(tmp_path: Path) -> None:
    deployment = admitted(tmp_path, DataBinding(PREPARED_LAKEBASE, PIN))
    assert deployment.data.pin == PIN
    plain = _deployment.installed_cohort(False)
    assert plain != _deployment.installed_cohort(True)


def test_lakebase_connects_with_verify_full_and_a_fresh_password() -> None:
    credentials = LakebaseCredentials(PIN.endpoint, generate=lambda _e: "tok")
    connection = connection_for(DataBinding(HOSTED, PIN), ENV, credentials=credentials)
    assert connection.password is not None and connection.password() == "tok"
    options = conninfo_to_dict(connection.conninfo)
    assert options["sslmode"] == "verify-full" and "password" not in options


def test_the_environment_cannot_redirect_a_pinned_endpoint() -> None:
    with pytest.raises(ValueError, match="PGHOST"):
        connection_for(
            DataBinding(HOSTED, PIN), {**ENV, "PGHOST": "elsewhere.example.net"}
        )


def test_a_dsn_deployment_needs_the_database_url_and_verify_full() -> None:
    with pytest.raises(ValueError, match="BATTEN_DATABASE_URL"):
        connection_for(DataBinding(), {})
    with pytest.raises(ValueError, match="verify-full"):
        connection_for(DataBinding(), {"BATTEN_DATABASE_URL": "host=h dbname=d"})
    ok = connection_for(
        DataBinding(),
        {"BATTEN_DATABASE_URL": "host=h dbname=d sslmode=verify-full"},
    )
    assert ok.password is None


@pytest.mark.parametrize(
    "flags",
    [
        ["--install", "--config", "source.json"],
        ["--install", "--prepared-migration", "plan.json"],
        ["--config", "source.json", "--approve-digest", "unapproved"],
    ],
)
def test_table_mutation_requires_prepared_pins_before_connect(
    flags: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden():
        raise AssertionError("unapproved table mutation reached connection setup")

    monkeypatch.setattr(_data_commands, "provisioning_dsn", forbidden)
    assert (
        _data_commands.tables_command(
            ["bundle", "deployment", "--login", "runtime", *flags],
            lambda *_: cast(
                _deployment.Deployment,
                SimpleNamespace(
                    data=SimpleNamespace(tables=True), source=b'{"modules": []}'
                ),
            ),
        )
        == 2
    )


def test_provisioning_on_lakebase_mints_for_the_named_role() -> None:
    credentials = LakebaseCredentials(PIN.endpoint, generate=lambda _e: "tok")
    binding = DataBinding(PREPARED_LAKEBASE, PIN)
    admin = provisioning_connection(
        binding, {"BATTEN_PROVISION_USER": "operator"}, credentials=credentials
    )
    options = conninfo_to_dict(admin.fresh_dsn())
    assert options["user"] == "operator" and options["password"] == "tok"
    assert options["sslmode"] == "verify-full" and options["host"] == PIN.host
    assert "password" not in conninfo_to_dict(admin.conninfo)


def test_provisioning_takes_one_source_of_credentials() -> None:
    dsn = "host=h dbname=d password=p sslmode=verify-full"
    both = {"BATTEN_PROVISION_DATABASE_URL": dsn, "BATTEN_PROVISION_USER": "operator"}
    with pytest.raises(ValueError, match="not both"):
        provisioning_connection(DataBinding(PREPARED_LAKEBASE, PIN), both)
    with pytest.raises(ValueError, match="is not set"):
        provisioning_connection(DataBinding(), {"BATTEN_PROVISION_USER": "operator"})
    with pytest.raises(ValueError, match="verify-full"):
        provisioning_connection(
            DataBinding(), {"BATTEN_PROVISION_DATABASE_URL": "host=h dbname=d"}
        )


def test_one_number_bounds_every_connection_of_the_process() -> None:
    assert ConnectionBudget.from_environment({}) == ConnectionBudget(8, 8)
    for total in (2, 5, 40):
        budget = ConnectionBudget.from_environment({
            "BATTEN_DATABASE_CONNECTIONS": str(total)
        })
        assert budget.calls + budget.stores == total and budget.stores >= 1
    for total in (3, 16, 41):
        budget = ConnectionBudget.of(total, agents=True)
        assert budget.calls + budget.stores + budget.agents == total
        assert budget.calls >= budget.stores == budget.agents >= 1
    with pytest.raises(ValueError, match="too small"):
        ConnectionBudget.of(2, agents=True)
    for bad in ("1", "0", "-4", "many", ""):
        with pytest.raises(ValueError, match="BATTEN_DATABASE_CONNECTIONS"):
            ConnectionBudget.from_environment({"BATTEN_DATABASE_CONNECTIONS": bad})
