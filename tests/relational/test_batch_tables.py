"""An application writes its own access record while it runs (CONTRACT-035 rule 6).

Nothing here opens a database connection to write: an operation's hook runs the declared
command as the application's batch actor, and the people's next read shows the change."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from batten.asgi import AppListing
from batten.capabilities import (
    BatchTablesBindingConfig,
    Context,
    Hook,
    PermissionBindingConfig,
    Proceed,
    permission_drafts,
)
from batten.capabilities.compose import CapabilityBindings, LateGate, compose
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.databricks import _data_commands
from batten.hosting.local import LocalApplication, LocalRuntime, LocalSettings
from batten.permissions import (
    LOCAL_APPROVER,
    LOCAL_POLICY,
    Ledger,
    MemoryStore,
    default_allow,
)
from batten.runtime import Host, create_host
from batten.tables.batch import BatchTablesError, parse_batch_tables
from batten.tables.execution import TableExecution
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.local.tables import install_tables
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from psycopg.conninfo import make_conninfo
from row_rule_library import (
    MEMBERSHIPS,
    PEOPLE,
    Everyone,
    Library,
    batch,
    open_library,
)
from row_rule_model import CONFIGURATION, model
from umf_access.unified import SessionError

pytestmark = pytest.mark.integration

ARTIFACT = ArtifactRef("library", "digest")
DECLARED = {
    "writes": ["grant_access", "revoke_access"],
    "reads": ["list_all_access"],
}
# `grant_access` and `list_all_access` are also host operations here, so a person can ask for
# a listed write and a listed read by name.
OPERATIONS = (
    Operation("admit_reader", True),
    Operation("exclude_reader", True),
    Operation("retitle_unlisted", True),
    Operation("grant_access", True),
    Operation("list_document", False),
    Operation("list_all_access", False),
)


class Capture:
    def __init__(self) -> None:
        self.frames: list[tuple[str, str, str, bool]] = []

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.frames.append((actor.subject, operation, status, mutation))


def access(document: str, person: str) -> dict[str, object]:
    return {
        "acc_document": {"string": document},
        "acc_role": {"string": PEOPLE[person]},
    }


def changing(command: str) -> Hook:
    """The application's policy would go here; this one does what it is asked."""

    async def hook(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        batch = context.batch_tables()
        inputs = access(str(call.inputs["document"]), str(call.inputs["reader"]))
        try:
            changed = await batch.write(command, inputs, key=str(call.key))
        except BatchTablesError as error:
            return OperationOutcome("denied", str(call.key), {}, error.code)
        held = await batch.read("list_all_access", {})
        return OperationOutcome(
            "succeeded", str(call.key), {"changed": changed, "held": len(held.rows)}
        )

    return hook


class Desk:
    def __init__(self, library: Library) -> None:
        self.library, self.audit = library, Capture()
        provider = library.tables.provider
        gate = LateGate()
        composed = compose(
            gate,
            self.audit,
            {"batch_tables": DECLARED},
            CapabilityBindings(
                batch_tables=BatchTablesBindingConfig(library.tables.batch)
            ),
            TableExecution(provider, OPERATIONS),
            {
                "admit_reader": changing("grant_access"),
                "exclude_reader": changing("revoke_access"),
                "retitle_unlisted": changing("retitle_document"),
            },
            {operation.id for operation in OPERATIONS},
        )
        self.host: Host = create_host(
            HostConfig(ARTIFACT, OPERATIONS, 8, 30.0),
            HostServices(Everyone(), self.audit, composed.execution),
        )
        gate.bind(self.host)

    async def ask(self, person: str, operation: str, **inputs: object):
        mutation = self.host.operations[operation].mutation
        key = str(uuid.uuid4()) if mutation else None
        return await self.host.invoke_scoped(
            OperationCall(operation, inputs, Actor(person), key)
        )

    async def documents(self, person: str) -> list[str]:
        outcome = await self.ask(person, "list_document")
        assert outcome.status == "succeeded", outcome
        rows = outcome.result["rows"]
        assert isinstance(rows, list)
        return [row["doc_id"] for row in rows]

    def stored(self) -> list[tuple[str, str]]:
        with self.library.batch() as db:
            return db.execute(
                "SELECT * FROM library_app.access ORDER BY 1, 2"
            ).fetchall()


@pytest.fixture(params=["local", "hosted-fake"])
async def desk(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncGenerator[Desk, None]:
    hosted = request.param != "local"
    fake = request.getfixturevalue("lakebase_fake") if hosted else None
    declared = parse_batch_tables(DECLARED)
    async with open_library(tmp_path, fake, declared) as library:
        desk = Desk(library)
        async with desk.host:
            assert await desk.host.admit(ARTIFACT)
            yield desk


async def test_a_declared_write_changes_what_a_person_reads_next(desk: Desk) -> None:
    assert await desk.documents("alex") == ["guide", "plan"]
    done = await desk.ask("casey", "exclude_reader", document="plan", reader="alex")
    assert (done.status, done.result) == ("succeeded", {"changed": 1, "held": 2})
    assert await desk.documents("alex") == ["guide"]
    again = await desk.ask("casey", "exclude_reader", document="plan", reader="alex")
    assert again.result == {"changed": 0, "held": 2}
    done = await desk.ask("casey", "admit_reader", document="plan", reader="alex")
    assert done.result == {"changed": 1, "held": 3}
    assert await desk.documents("alex") == ["guide", "plan"]
    # The write is recorded under the person whose call caused it, before and after.
    batch = [frame for frame in desk.audit.frames if ":batch:" in frame[1]]
    assert batch[:4] == [
        ("casey", "tables:batch:revoke_access", "started", True),
        ("casey", "tables:batch:revoke_access", "ok", True),
        ("casey", "tables:batch:list_all_access", "started", False),
        ("casey", "tables:batch:list_all_access", "ok", False),
    ]


async def test_a_person_cannot_run_a_listed_write(desk: Desk) -> None:
    """By operation name through the host, or through the table port, even as a batch actor
    and with every grant: only the hook's context reaches the batch role."""
    before = desk.stored()
    outcome = await desk.ask("blake", "grant_access", **access("plan", "blake"))
    assert (outcome.status, outcome.code) == ("denied", "DENIED")
    assert desk.audit.frames[-1] == ("blake", "grant_access", "denied", True)
    for actor in (Actor("blake"), Actor("application", kind="batch")):
        assert await desk.library.tables.provider.execute(
            actor,
            "grant_access",
            access("plan", "blake"),
            key="k-1",
            phase="invoke",
            mutation=True,
        ) == {"error": {"code": "DENIED"}}
    assert desk.stored() == before
    assert await desk.documents("blake") == ["guide"]


async def test_a_person_and_the_batch_actor_share_a_listed_read(desk: Desk) -> None:
    """One command, two actors: a person gets the rows that name them, the batch actor all."""
    everything = desk.stored()
    assert len(everything) == 3
    for person, documents in (
        ("alex", ["guide", "plan"]),
        ("blake", ["guide"]),
        ("casey", []),
    ):
        outcome = await desk.ask(person, "list_all_access")
        assert outcome.status == "succeeded", outcome
        own = [{"acc_document": d, "acc_role": PEOPLE[person]} for d in documents]
        assert outcome.result["rows"] == own
    # Recorded as the person's own read, not as a use of the batch actor.
    assert not [frame for frame in desk.audit.frames if ":batch:" in frame[1]]

    # The person-only port looks every actor up as a person, so naming the batch actor fails.
    with pytest.raises(SessionError, match="no grant for this session kind"):
        await desk.library.tables.provider.execute(
            Actor("application", kind="batch"),
            "list_all_access",
            {},
            key=None,
            phase="query",
            mutation=False,
        )

    # The same command from a hook, for a person who has no row, sees every record.
    done = await desk.ask("casey", "exclude_reader", document="none", reader="casey")
    assert done.result == {"changed": 0, "held": len(everything)}


async def test_an_undeclared_write_is_refused(desk: Desk) -> None:
    """The model has the command and the hook asks for it, but the application did not
    declare it, so it does not run as the batch actor."""
    outcome = await desk.ask("alex", "retitle_unlisted", document="plan", reader="alex")
    assert (outcome.status, outcome.code) == ("denied", "undeclared_operation")
    assert [frame for frame in desk.audit.frames if ":batch:" in frame[1]] == [
        ("alex", "tables:batch:retitle_document", "undeclared_operation", True)
    ]
    refused = await desk.library.tables.batch.execute(
        "retitle_document", {}, key="k-1", mutation=True
    )
    assert refused == {"error": {"code": "DENIED"}}


async def test_a_hosted_login_needs_the_operator_to_grant_the_batch_role(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The install does not let the runtime login act as the batch role. An operator does,
    once, and a person's role still is not a member of it."""
    source = tmp_path / "library.umf.json"
    source.write_text(json.dumps(model()))
    with lakebase_fake.database() as name:
        admin_dsn = lakebase_fake.provisioning_dsn(name)
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            install_tables(admin, source, CONFIGURATION, PEOPLE, MEMBERSHIPS, APP)
        credentials = lakebase_fake.credentials()
        connection = HostedConnection(
            lakebase_fake.conninfo(name, APP),
            credentials.password_sync,
            credentials.invalidate,
        )

        async def opened(declared: Mapping[str, object]) -> None:
            tables = HostedTables(
                connection,
                source,
                Everyone(),
                os.urandom(64),
                parse_batch_tables(declared),
            )
            await tables.open()
            await tables.aclose()

        with pytest.raises(ValueError, match="--grant-batch"):
            await opened(DECLARED)
        for wrong in ({"writes": ["list_document"]}, {"writes": ["absent"]}):
            with pytest.raises(ValueError, match="does not declare"):
                await opened(wrong)

        monkeypatch.setattr(_data_commands, "provisioning_dsn", lambda data: admin_dsn)
        admitted: Any = SimpleNamespace(data=SimpleNamespace(tables=True))

        def grant(login: str) -> int:
            argv = ["bundle", "deployment", "--login", login, "--grant-batch"]
            return _data_commands.tables_command(argv, lambda *_: admitted)

        # The server's own text would name the roles.
        capsys.readouterr()
        assert grant("absent_login") == 2
        assert "".join(capsys.readouterr()) == (
            "tables-migrate refused: batch_grant_refused (SQLSTATE 42704)\n"
        )
        with psycopg.connect(lakebase_fake.admin, autocommit=True) as admin:
            admin.execute("CREATE ROLE library_clerk LOGIN PASSWORD 'fabricated'")
            admin.execute("GRANT pg_read_all_data TO library_clerk")
        clerk = make_conninfo(admin_dsn, user="library_clerk", password="fabricated")
        admin_dsn, owner = clerk, admin_dsn
        assert grant(APP) == 2  # an operator who may not grant the role
        assert "".join(capsys.readouterr()) == (
            "tables-migrate refused: batch_grant_refused (SQLSTATE 42501)\n"
        )
        admin_dsn = owner
        assert [grant(APP), grant(APP)] == [0, 0]
        await opened(DECLARED)


class Reaching(TableExecution):
    """An execution that tries to write the access record itself, outside any hook."""

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        if call.operation != "retitle_unlisted":
            return await super().invoke(call)
        assert not hasattr(self.tables, "batch")
        answers = [
            await self.tables.execute(
                actor,
                "grant_access",
                access("guide", "casey"),
                key=call.key,
                phase="invoke",
                mutation=True,
            )
            for actor in (call.actor, Actor("application", kind="batch"))
        ]
        return OperationOutcome("succeeded", str(call.key), {"answers": answers})


async def test_the_local_host_keeps_batch_writes_behind_hooks_and_the_ledger(
    tmp_path: Path,
) -> None:
    """`LocalApplication.capability_settings` is the only place an application declares it.
    Its execution has no way to the batch actor, so revoking the grant stops every write."""
    settings = {"batch_tables": DECLARED}
    ledger = Ledger(MemoryStore(), LOCAL_POLICY)
    grants = await default_allow(
        ledger, "library", "r1", "a" * 64, permission_drafts(settings)
    )
    assets, source = tmp_path / "assets", tmp_path / "library.umf.json"
    assets.mkdir()
    (assets / "index.html").write_text("<h1>library</h1>")
    (assets / "library.svg").write_text("<svg/>")
    source.write_text(json.dumps(model()))
    names = [operation.id for operation in OPERATIONS]
    granted = {
        "profile": {},
        "operations": [*names, *(f"tables.{name}" for name in names)],
    }
    application = LocalApplication(
        AppListing("library", "Library", "Fabricated library", "library.svg"),
        ARTIFACT,
        source,
        assets,
        OPERATIONS,
        dict.fromkeys(PEOPLE, granted),
        PEOPLE,
        MEMBERSHIPS,
        CONFIGURATION,
        lambda tables, subjects: Reaching(tables, OPERATIONS),
        capability_settings=settings,
        permissions=PermissionBindingConfig(ledger, "library", "r1", grants),
        hooks={"admit_reader": changing("grant_access")},
    )
    local = LocalRuntime(
        application,
        LocalSettings(tmp_path / "data", 8820, 4, 60.0, 16384, 16, 600.0),
    )
    await local.initialize()
    await local.open()
    try:
        await local.host.start()
        assert await local.host.admit(ARTIFACT)
        actor = local.identities.resolve(local.identities.login("alex"))
        assert actor is not None

        async def ask(operation: str, inputs: Mapping[str, object]) -> OperationOutcome:
            call = OperationCall(operation, inputs, actor, str(uuid.uuid4()))
            return await local.host.invoke_scoped(call)

        done = await ask("admit_reader", {"document": "plan", "reader": "casey"})
        assert done.result == {"changed": 1, "held": 1}
        refused = await ask("grant_access", access("guide", "casey"))
        assert (refused.status, refused.code) == ("denied", "DENIED")
        denied = {"error": {"code": "DENIED"}}
        reached = await ask("retitle_unlisted", {})
        assert reached.result == {"answers": [denied, denied]}

        for grant in list(ledger._state.grants):
            await ledger.revoke(grant, "audit finding", LOCAL_APPROVER)
        late = await ask("admit_reader", {"document": "guide", "reader": "casey"})
        assert (late.status, late.code) == ("denied", "permission_denied")
        reached = await ask("retitle_unlisted", {})
        assert reached.result == {"answers": [denied, denied]}
        with batch(local.tables.server.get_uri()) as db:
            assert db.execute("SELECT * FROM library_app.access").fetchall() == [
                ("plan", PEOPLE["casey"])
            ]
    finally:
        await local.aclose()


__all__ = ["lakebase_fake"]
