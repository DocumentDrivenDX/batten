from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn

import prepare_databricks_app
import pytest
from batten.capabilities import Context, Proceed
from batten.capabilities.compose import LateGate
from batten.contracts import (
    Actor,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.governed.databricks import DatabricksSql
from batten.hosting.databricks import _deployment, _job_command
from batten.hosting.databricks.__main__ import create_app
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    NoCredentials,
    check_bindings,
    compose_capabilities,
    effective_bindings,
)
from batten.hosting.databricks._composition import hosted_execution
from batten.hosting.databricks._deployment import (
    REQUIREMENT,
    Deployment,
    job_requirements,
    load,
)
from batten.hosting.databricks._job import JobRequest, run_job
from batten.hosting.databricks._job_command import execute_job
from batten.hosting.databricks._routes import call_in_scope
from batten.hosting.databricks._serving import Limits, Serving
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.hosting.local.artifacts import LocalObservations
from batten.permissions import (
    LOCAL_POLICY,
    Approver,
    Ledger,
    MemoryStore,
    PermissionsError,
    Policy,
    Store,
)
from batten.permissions.sqlite import SqliteEventStore
from batten.runtime import create_host
from starlette.requests import Request
from test_databricks_jobs_deployment import JOBS, SP, USER, Log, build, identities

OPS = Approver("ops", frozenset({"operator"}))
TABLE = "main.sales.invoices"
GOVERNED = {"sources": [{"id": "invoices", "table": TABLE, "access": "read"}]}
CAPABILITIES = {"hooks": ["submit"], "governed_data": GOVERNED}
ORIGIN = "https://app.example.cloud.databricks.com"


class DurableStore(MemoryStore):
    durable = True


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)
    monkeypatch.setattr(
        prepare_databricks_app,
        "compile_install_statements",
        lambda _command: ["SELECT 1"],
    )


def deploy(
    tmp_path: Path,
    capabilities: object | None = CAPABILITIES,
    jobs: object | None = None,
) -> Deployment:
    people = identities(service=jobs is not None)
    archive, directory, approval = build(tmp_path, jobs, people, capabilities)
    return load(directory, archive, approval)


class Api:
    def __init__(self) -> None:
        self.tokens: list[str] = []
        self.statements: list[str] = []
        self.warehouses: list[str] = []

    def for_token(self, token: str) -> object:
        self.tokens.append(token)
        return self

    def execute_statement(self, **call: object) -> object:
        self.statements.append(str(call["statement"]))
        self.warehouses.append(str(call["warehouse_id"]))
        column = SimpleNamespace(name="id", type_name="STRING")
        return SimpleNamespace(
            status=SimpleNamespace(state="SUCCEEDED", error=None),
            result=SimpleNamespace(data_array=[["inv-1"]]),
            manifest=SimpleNamespace(schema=SimpleNamespace(columns=[column])),
        )


def bindings(api: Api, store: Store | None = None):
    sql = DatabricksSql(api.for_token, "wh-1", lambda name, value: (name, value))
    seen: list[object] = []

    async def hook(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        result = await context.catalog().source("invoices").query(["id"])
        seen.append(result.rows)
        return await proceed()

    return (
        DatabricksBindings(
            store or DurableStore(), hooks={"submit": hook}, governed=sql
        ),
        seen,
    )


class Provider:
    def __init__(self) -> None:
        self.calls: list[OperationCall] = []

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append(call)
        return OperationOutcome("succeeded", call.key or "", {})

    async def aclose(self) -> None:
        return None


def request_for(token: str | None) -> Request:
    headers = [(b"x-forwarded-access-token", token.encode())] if token else []
    return Request({"type": "http", "headers": headers})


async def approve(
    store: MemoryStore, deployment: Deployment, outcome="approve"
) -> None:
    ledger = Ledger(store, Policy())
    application, revision = deployment.artifact.id, deployment.artifact.digest
    for item in await ledger.pending(OPS):
        assert (item.request.application, item.request.revision) == (
            application,
            revision,
        )
        await ledger.decide(
            item.request.id,
            outcome,
            OPS,
            decision_id=f"d-{item.request.id}",
            expected_version=item.version,
        )


def test_admits_declared_hooks_and_capability_settings(tmp_path: Path) -> None:
    deployment = deploy(tmp_path)
    assert deployment.hooks == ("submit",) and deployment.composed
    assert deployment.settings == {"governed_data": GOVERNED}
    modules = json.loads((tmp_path / "host.umf.json").read_text())
    names = [m["id"] for m in modules["extensions"]["batten.host"]["modules"]]
    assert names == ["batten.databricks.apps", "batten.databricks.capabilities"]


def test_a_release_without_hooks_or_capabilities_is_unchanged(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, capabilities=None)
    assert not deployment.composed and deployment.hooks == ()
    check_bindings(deployment, None)


def test_jobs_alone_do_not_need_the_capability_host(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, capabilities=None, jobs=JOBS)
    assert deployment.jobs is not None and not deployment.composed
    assert set(deployment.settings) == {"jobs", "schedules"}


def test_a_hook_for_an_operation_the_release_lacks_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="hook names an operation"):
        deploy(tmp_path, {"hooks": ["missing"]})


@pytest.mark.parametrize("name", ["channels", "directory"])
def test_capabilities_this_host_does_not_wire_are_refused(name: str) -> None:
    entry = {
        "id": name,
        "interface": {"id": f"batten.{name}", "version": "1"},
        "required": True,
        "settings": {name: []},
    }
    with pytest.raises(ValueError, match=f"unsupported requirement: {name}$"):
        job_requirements([REQUIREMENT, entry])


def test_preparing_a_deployment_that_declares_a_directory_is_refused(
    tmp_path: Path,
) -> None:
    declared = {**CAPABILITIES, "directory": {"read": ["self"]}}
    with pytest.raises(ValueError, match="unsupported capabilities file: directory$"):
        deploy(tmp_path, declared)


def test_hook_declarations_name_an_operation_and_nothing_else(tmp_path: Path) -> None:
    deploy(tmp_path)
    descriptor = json.loads((tmp_path / "application.umf.json").read_text())
    hooks = descriptor["extensions"]["batten.application"]["hooks"]
    assert hooks == [{"operation": "submit"}]


def test_the_host_refuses_to_serve_capabilities_without_a_durable_ledger(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    api = Api()
    with pytest.raises(ValueError, match="operator bindings required"):
        check_bindings(deployment, None)
    with pytest.raises(ValueError, match="operator bindings required"):
        create_app(deployment, "dsn", ORIGIN, tmp_path / "audit")
    for store in (MemoryStore(), SqliteEventStore(tmp_path / "ledger.sqlite3")):
        refused, _ = bindings(api, store)
        with pytest.raises(ValueError, match="durable permission ledger"):
            create_app(deployment, "dsn", ORIGIN, tmp_path / "audit", refused)
    local = DatabricksBindings(DurableStore(), policy=LOCAL_POLICY, hooks={})
    with pytest.raises(ValueError, match="default-allow"):
        check_bindings(deployment, local)
    other = DatabricksBindings(DurableStore(), hooks={})
    with pytest.raises(ValueError, match="differ from the hooks"):
        check_bindings(deployment, other)
    ready, _ = bindings(api)
    create_app(deployment, "dsn", ORIGIN, tmp_path / "audit", ready)


async def test_required_permissions_gate_admission_until_approved(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    store = DurableStore()
    ready, _ = bindings(Api(), store)
    args = (NoCredentials(), Log(), Provider())
    with pytest.raises(PermissionsError, match="permission_pending"):
        await hosted_execution(deployment, ready, *args)
    await approve(store, deployment, "deny")
    with pytest.raises(PermissionsError, match="permission_denied"):
        await hosted_execution(deployment, ready, *args)


async def test_a_person_runs_governed_data_on_their_own_token(tmp_path: Path) -> None:
    deployment = deploy(tmp_path)
    store, api = DurableStore(), Api()
    ready, seen = bindings(api, store)
    identity = DatabricksIdentities(deployment)
    log = LocalObservations(tmp_path / "audit", deployment.artifact.id, timeout_ms=5000)
    (tmp_path / "audit").mkdir()
    provider = Provider()
    with pytest.raises(PermissionsError):
        await compose_capabilities(
            deployment, ready, identity.credentials, log, provider, LateGate()
        )
    await approve(store, deployment)
    execution, gate = await hosted_execution(
        deployment, ready, identity.credentials, log, provider
    )
    operations = (Operation("snapshot", False), Operation("submit", True))
    host = create_host(
        HostConfig(deployment.artifact, operations, 2, 5.0),
        HostServices(identity, log, execution, "owned"),
    )
    gate.bind(host)
    person = Actor(USER, session="123@456")
    async with host:
        assert await host.admit(deployment.artifact)
        call = OperationCall("submit", {}, person, "a" * 32)
        with identity.bind(person, request_for("tok-person")):
            outcome = await call_in_scope(host, call, True)
        assert outcome.status == "succeeded" and seen == [(("inv-1",),)]
        assert api.tokens == ["tok-person"]
        with identity.bind(person, request_for(None)):
            refused = await call_in_scope(
                host, OperationCall("submit", {}, person, "b" * 32), True
            )
        assert refused.status != "succeeded" and api.tokens == ["tok-person"]
        with identity.bind(person, request_for("tok-person")):
            bare = await call_in_scope(
                host, OperationCall("submit", {}, person, "c" * 32), False
            )
        assert (bare.status, bare.code) == ("denied", "no_scope")
    await log.aclose()
    audit = (tmp_path / "audit" / "audit.jsonl").read_text()
    assert "governed:read:invoices" in audit and "tok-person" not in audit


async def test_forwarded_credentials_belong_to_the_signed_in_person_only(
    tmp_path: Path,
) -> None:
    identity = DatabricksIdentities(deployment := deploy(tmp_path))
    person = Actor(USER, session="123@456")
    service = Actor(SP, session="x", kind="batch")
    credentials = identity.credentials
    assert await credentials.credential(person) is None
    with identity.bind(person, request_for("tok")):
        assert await credentials.credential(person) == "tok"
        assert await credentials.credential(Actor(USER, session="other")) is None
        assert await credentials.credential(service) is None
        assert (
            await credentials.credential(Actor(USER, session="123@456", kind="batch"))
            is None
        )
    assert await credentials.credential(person) is None
    assert await NoCredentials().credential(person) is None
    assert deployment.identities[USER]["id"] == "123@456"


async def test_a_job_of_a_composed_deployment_needs_the_same_composition(
    tmp_path: Path,
) -> None:
    deployment = deploy(
        tmp_path,
        {"hooks": ["submit"], "governed_data": GOVERNED},
        jobs=JOBS,
    )
    provider = Provider()
    with pytest.raises(ValueError, match="bindings required"):
        await run_job(deployment, provider, Log(), JobRequest("submit", {}, "r"))
    assert provider.calls == []


AUTHORS = ("user:dana@example.invalid",)


async def authors_on_the_request(
    deployment: Deployment, given: DatabricksBindings, environment: tuple[str, ...]
) -> tuple[str, ...]:
    chosen = effective_bindings(deployment, given, environment)
    assert chosen is not None
    with pytest.raises(PermissionsError, match="permission_pending"):
        await hosted_execution(deployment, chosen, NoCredentials(), Log(), Provider())
    assert chosen.ledger is not None
    (item,) = (await Ledger(chosen.ledger, Policy()).pending(OPS))[:1]
    return tuple(a for a in item.request.authors if a != item.request.requested_by)


async def test_an_author_from_the_environment_cannot_approve_the_release(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    store = DurableStore()
    given, _ = bindings(Api(), store)
    assert given.authors == ()
    assert await authors_on_the_request(deployment, given, AUTHORS) == AUTHORS
    ledger = Ledger(store, Policy())
    (item,) = (await ledger.pending(OPS))[:1]
    author = Approver(AUTHORS[0], frozenset({"operator"}))
    with pytest.raises(PermissionsError, match="approval_self"):
        await ledger.decide(
            item.request.id,
            "approve",
            author,
            decision_id="d-author",
            expected_version=item.version,
        )


async def test_authors_set_in_code_and_the_environment_when_equal(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    both = replace(given, authors=AUTHORS)
    assert effective_bindings(deployment, both, AUTHORS) is both
    assert await authors_on_the_request(deployment, both, AUTHORS) == AUTHORS


def test_authors_in_code_and_in_the_environment_that_differ_are_refused(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    with pytest.raises(ValueError, match="BATTEN_MANIFEST_AUTHORS"):
        effective_bindings(
            deployment, replace(given, authors=("user:ben@example.invalid",)), AUTHORS
        )


def test_without_authors_anywhere_the_list_stays_empty(tmp_path: Path) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    assert effective_bindings(deployment, given, ()) is given
    kept = effective_bindings(deployment, replace(given, authors=AUTHORS), ())
    assert kept is not None and kept.authors == AUTHORS


def test_the_app_host_takes_the_environments_authors_for_its_own_bindings(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    serving = Serving(
        deployment,
        "dsn",
        tmp_path / "audit",
        DatabricksIdentities(deployment),
        given,
        None,
        AUTHORS,
        Limits(),
    )
    assert serving.bindings is not None and serving.bindings.authors == AUTHORS


async def test_a_job_takes_the_environments_authors_for_its_own_bindings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = deploy(tmp_path, jobs=JOBS)
    given, _ = bindings(Api())
    seen: list[DatabricksBindings | None] = []

    def stop(
        _deployment: object,
        _hosted: object,
        chosen: DatabricksBindings | None,
        *_: object,
    ) -> NoReturn:
        seen.append(chosen)
        raise RuntimeError("stopped")

    monkeypatch.setattr(_job_command, "_staged", stop)
    with pytest.raises(RuntimeError, match="stopped"):
        await execute_job(
            deployment,
            "postgresql://batten@localhost/none",
            tmp_path / "audit",
            JobRequest("submit", {}, "r"),
            given,
            authors=AUTHORS,
        )
    assert seen[0] is not None and seen[0].authors == AUTHORS


def test_the_same_authors_in_another_order_or_with_space_are_equal(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    both = replace(given, authors=("b", "a", "a"))
    assert effective_bindings(deployment, both, (" a", "b ")) is both


def test_a_difference_in_letter_case_is_refused_and_both_lists_are_shown(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    with pytest.raises(ValueError, match=r"\(Dana\).*\(dana\)"):
        effective_bindings(deployment, replace(given, authors=("dana",)), ("Dana",))


async def test_a_revision_recorded_without_authors_warns_at_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    deployment = deploy(tmp_path)
    store = DurableStore()
    given, _ = bindings(Api(), store)
    await authors_on_the_request(deployment, given, ())
    assert "do not apply" not in caplog.text
    await authors_on_the_request(deployment, given, AUTHORS)
    assert caplog.text.count("do not apply to this revision") == 1
    assert "new release revision" in caplog.text
    assert AUTHORS[0] not in caplog.text
