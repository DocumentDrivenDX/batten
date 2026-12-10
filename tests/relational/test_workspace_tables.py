"""The relational `TablePort` cases on `HostedTables` over a real Lakebase database.

Skipped unless `scripts/workspace_stores.py` set the environment. The workspace identity
installs the approval-desk tables (it creates the person roles and is the runtime login), then
`HostedTables` runs with a credential minted through `batten.lakebase` for every connection."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, LiteralString, cast

import psycopg
import pytest
from approval_desk.cli import application
from approval_desk.operations import ApprovalOperations
from batten.asgi import LocalIdentities
from batten.contracts import OperationCall, OperationOutcome
from batten.lakebase import LakebaseCredentials
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.hosted_tables import HostedTables, read_installation
from batten.umf_postgres.local.tables import install_tables
from psycopg import sql
from psycopg.conninfo import make_conninfo
from umf_access.lifecycle.catalog import CatalogError
from workspace_support import conninfo, credential, load, setting

pytestmark = pytest.mark.workspace
ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"


def people(tmp_path: Path) -> tuple[Any, LocalIdentities, dict[str, str]]:
    assets = tmp_path / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "index.html").write_text("<h1>app</h1>")
    app = application(MODEL, assets)
    identities = LocalIdentities(app.people, max_sessions=32, ttl_seconds=600.0)
    return app, identities, {r: s for s, r in app.native_people.items()}


class Desk:
    """One running provider and the people who can call it."""

    def __init__(
        self,
        tables: HostedTables,
        identities: LocalIdentities,
        subjects: dict[str, str],
    ) -> None:
        self.identities = identities
        self.tables = tables
        self.operations = ApprovalOperations(tables.provider, subjects)

    def call(
        self, operation: str, inputs: dict[str, object], key: str | None = None
    ) -> OperationCall:
        actor = self.identities.resolve(self.identities.login("alex") or "")
        assert actor is not None
        return OperationCall(operation, inputs, actor, key, "invoke")

    async def submit(self, title: str, key: str) -> OperationOutcome:
        return await self.operations.invoke(self.call("submit", {"title": title}, key))

    async def titles(self) -> list[str]:
        outcome = await self.operations.invoke(self.call("list", {}))
        assert outcome.status == "succeeded"
        return [
            row["title"] for row in cast(list[dict[str, str]], outcome.result["rows"])
        ]


@pytest.fixture(autouse=True)
def configured(request: pytest.FixtureRequest) -> None:
    path = request.config.getoption("--workspace-config")
    if not path:
        pytest.skip("workspace run only")
    load(path)


def hosted() -> HostedConnection:
    credentials = LakebaseCredentials(
        setting("ENDPOINT"), generate=lambda _: credential()
    )
    return HostedConnection(
        conninfo(), credentials.password_sync, credentials.invalidate
    )


INSTALLED: list[BaseException] = []
EXTERNAL_REASON = (
    "UMF refuses the install: every Lakebase role can execute functions outside its schema "
    "(public.grant_* are executable by PUBLIC), which UMF reports as external-authority-present"
)


def external_authority(error: BaseException) -> bool:
    return isinstance(error, CatalogError) and "external-authority-present" in str(
        error
    )


def refused(error: BaseException) -> None:
    """Report a known Lakebase refusal as an expected failure, anything else as itself."""
    if external_authority(error):
        pytest.xfail(EXTERNAL_REASON)
    if isinstance(error, psycopg.errors.DuplicateObject) and any(
        map(external_authority, INSTALLED)
    ):  # the refused attempt left its roles behind
        pytest.xfail(EXTERNAL_REASON)
    pytest.fail(f"install failed: {error!r}")


@pytest.fixture
def installed(tmp_path: Path) -> None:
    """Install once per database (a second job run finds the tables already there). A failed
    install is reported by every test alike instead of as a half-made role."""
    if INSTALLED:
        refused(INSTALLED[0])
    app, _, _ = people(tmp_path)
    with psycopg.connect(
        make_conninfo(conninfo(), password=credential()), autocommit=True
    ) as admin:
        try:
            read_installation(admin)
        except psycopg.Error:
            try:
                install_tables(
                    admin,
                    MODEL,
                    app.database,
                    app.native_people,
                    app.memberships,
                    setting("USER"),
                )
            except Exception as error:
                INSTALLED.append(error)
                refused(error)
                raise


EXTERNAL: dict[str, LiteralString] = {
    "database CREATE": "SELECT has_database_privilege(%(r)s, current_database(), 'CREATE')",
    "schema CREATE": """SELECT string_agg(nspname, ',') FROM pg_namespace n WHERE nspname !~ '^pg_'
        AND nspname <> 'information_schema' AND has_schema_privilege(%(r)s, n.oid, 'CREATE')""",
    "table privileges": """SELECT string_agg(DISTINCT n.nspname, ',') FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname !~ '^pg_'
        AND n.nspname <> 'information_schema' AND c.relkind IN ('r','p','v','m','f')
        AND has_table_privilege(%(r)s, c.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')""",
    "function EXECUTE": """SELECT string_agg(DISTINCT n.nspname, ',') FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname !~ '^pg_'
        AND n.nspname <> 'information_schema' AND has_function_privilege(%(r)s, p.oid, 'EXECUTE')""",
    "functions": """SELECT string_agg(DISTINCT n.nspname || '.' || p.proname || coalesce(' [' || e.extname || ']', ''), ', ')
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        LEFT JOIN pg_depend d ON d.objid = p.oid AND d.deptype = 'e'
        LEFT JOIN pg_extension e ON e.oid = d.refobjid
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
        AND has_function_privilege(%(r)s, p.oid, 'EXECUTE')""",
    "foreign server USAGE": """SELECT string_agg(srvname, ',') FROM pg_foreign_server s
        WHERE has_server_privilege(%(r)s, s.oid, 'USAGE')""",
}


def test_which_external_authority_a_new_role_has() -> None:
    """Probe: UMF refuses a role that holds authority outside its schema. This lists, on this
    Lakebase database, what a brand-new role already holds (printed for the record)."""
    name = "batten_probe_role"
    with psycopg.connect(
        make_conninfo(conninfo(), password=credential()), autocommit=True
    ) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(name)))
        for label, query in EXTERNAL.items():
            row = admin.execute(query, {"r": name}).fetchone()
            print(f"external authority: {label}: {row[0] if row else None}")


async def start(tmp_path: Path) -> Desk:
    _, identities, subjects = people(tmp_path)
    tables = HostedTables(hosted(), MODEL, identities, os.urandom(64))
    await tables.open()
    return Desk(tables, identities, subjects)


@pytest.fixture
async def desk(installed: None, tmp_path: Path) -> AsyncGenerator[Desk, None]:
    running = await start(tmp_path)
    try:
        yield running
    finally:
        await running.tables.aclose()


def fresh(label: str) -> str:
    return f"{label}-{uuid.uuid4().hex[:8]}"


async def test_a_write_is_read_back(desk: Desk) -> None:
    title = fresh("laptop")
    written = await desk.submit(title, fresh("k"))
    assert written.status == "succeeded"
    assert title in await desk.titles()


async def test_the_same_key_replays_the_first_result(desk: Desk) -> None:
    title, key = fresh("laptop"), fresh("k")
    first = await desk.submit(title, key)
    again = await desk.submit(title, key)
    assert first.result["recovered"] is False
    assert again.result["recovered"] is True
    assert (await desk.titles()).count(title) == 1


async def test_the_same_key_with_another_body_is_refused(desk: Desk) -> None:
    title, key = fresh("laptop"), fresh("k")
    await desk.submit(title, key)
    other = await desk.submit(fresh("monitor"), key)
    assert other.status != "succeeded"
    assert (await desk.titles()).count(title) == 1


async def test_a_person_without_the_operation_never_reaches_the_database(
    desk: Desk,
) -> None:
    title = fresh("laptop")
    await desk.submit(title, fresh("k"))
    rows = cast(
        list[dict[str, str]],
        (await desk.operations.invoke(desk.call("list", {}))).result["rows"],
    )
    request_id = next(row["id"] for row in rows if row["title"] == title)
    denied = await desk.operations.invoke(
        desk.call(
            "decide",
            {"id": request_id, "revision": "r", "decision": "approved"},
            fresh("k"),
        )
    )
    assert denied.status == "denied"


async def test_invalid_input_is_refused_before_any_statement(desk: Desk) -> None:
    refused = await desk.operations.invoke(
        desk.call("submit", {"title": ""}, fresh("k"))
    )
    assert refused.status == "invalid"


async def test_a_second_provider_on_the_same_database_sees_the_rows(
    desk: Desk, tmp_path: Path
) -> None:
    title = fresh("laptop")
    await desk.submit(title, fresh("k"))
    second = await start(tmp_path)
    try:
        assert title in await second.titles()
    finally:
        await second.tables.aclose()


async def test_tables_first_call_after_restart(desk: Desk) -> None:
    """After the endpoint suspended and the script waited for it, the first write succeeds."""
    title = fresh("laptop")
    assert (await desk.submit(title, fresh("k"))).status == "succeeded"
    assert title in await desk.titles()
