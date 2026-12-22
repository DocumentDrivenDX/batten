"""A job asks whether fabricated people are still admitted, on local PostgreSQL 18, on the local
host and through the Databricks host's job runner. The Databricks worker is a fake; nothing here
ran on a workspace."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import psycopg
import pytest
from approval_desk.cli import application
from batten.capabilities import Context, PeopleError, Person, Proceed
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import DatabricksBindings, with_ledger
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._job import JobRequest, run_job
from batten.hosting.databricks._stores import durable_audit, store_family
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.hosting.local.artifacts import LocalObservations
from batten.jobs import job
from batten.permissions import PermissionsError
from batten.postgres.permissions import LedgerKeys
from pgsupport import LOGIN, PgServer, q
from test_databricks_capabilities import Provider, approve
from test_databricks_jobs_deployment import JOBS, SP, USER, build, identities
from test_local_runtime import MODEL, free_port

pytestmark = pytest.mark.integration
PEOPLE = {"operations": ["read"]}
FRAME = "people:read:roster"
OTHER = "user:other@example.org"


class Asking:
    """A hook that asks about each subject and keeps what it was told."""

    def __init__(self, *subjects: str) -> None:
        self.subjects = subjects
        self.told: list[Person | str | None] = []

    async def hook(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        for subject in self.subjects:
            try:
                self.told.append(await context.person(subject))
            except PeopleError as error:
                self.told.append(error.code)
        return OperationOutcome("succeeded", call.key or "", {})


def desk(tmp_path: Path, asking: Asking, *, declared: bool = True) -> LocalRuntime:
    """The approval desk with a job whose function has the hook. Alex's entry has roles."""
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<h1>app</h1>")
    (assets / "thumbnail.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    base = application(MODEL, assets)
    people = {
        **base.people,
        "alex": {**base.people["alex"], "roles": ["requester"]},
        "worker": {"profile": {"name": "Worker"}, "operations": ["submit"]},
    }
    settings: dict[str, object] = {"jobs": [{"id": "sweep", "function": "submit"}]}
    if declared:
        settings["people"] = PEOPLE
    given = replace(
        base,
        people=people,
        roles=frozenset({"requester"}),
        capability_settings=settings,
        hooks={"submit": asking.hook},
        job_subject="worker",
        job_interval_seconds=3600.0,
        graphql=None,
    )
    limits = LocalSettings(tmp_path / "data", free_port(), 4, 60.0, 16384, 16, 600.0)
    return LocalRuntime(given, limits)


async def sweep(local: LocalRuntime, key: str) -> None:
    """Start the job as a person does and let the supervisor run it as the application."""
    actor = local.identities.resolve(local.identities.login("alex"))
    assert actor is not None and local.jobs is not None
    scope = await local.host.open_scope(actor, key)
    run = await job(local.capabilities.context(scope), "sweep").start({}, run_key=key)
    await local.jobs.tick()
    await local.jobs.supervisor.drain()
    assert (await run.record()).state == "succeeded"
    await local.host.close_scope(scope)


async def opened(local: LocalRuntime) -> None:
    await local.initialize()
    await local.open()
    await local.host.start()
    assert await local.host.admit(local.application.artifact)


def frames(audit: Path) -> list[dict[str, Any]]:
    lines = (audit / "audit.jsonl").read_text().splitlines()
    return [f for f in map(json.loads, lines) if FRAME in json.dumps(f)]


async def test_a_local_job_asks_and_a_revoked_person_is_not_admitted(
    tmp_path: Path,
) -> None:
    asking = Asking("alex", "blake", "mallory", "worker")
    local = desk(tmp_path, asking)
    await opened(local)
    try:
        await sweep(local, "first")
        alex = Person("alex", frozenset({"requester"}), True)
        # Blake's entry names operations only, so no role is made up.
        assert asking.told == [alex, Person("blake", frozenset(), False), None, None]
        asking.told.clear()
        local.identities.revoke("blake")
        await sweep(local, "second")
        assert asking.told == [alex, None, None, None]
    finally:
        await local.aclose()
    found = frames(tmp_path / "data")
    assert len(found) == 16
    text = json.dumps(found)
    for private in ("requester", "alex", "blake", "mallory"):
        assert private not in text


async def test_a_local_person_and_an_undeclared_job_are_refused(
    tmp_path: Path,
) -> None:
    asking = Asking("blake")
    (tmp_path / "declared").mkdir()
    local = desk(tmp_path / "declared", asking)
    await opened(local)
    try:
        actor = local.identities.resolve(local.identities.login("alex"))
        assert actor is not None
        scope = await local.host.open_scope(actor, "a" * 32)
        await local.host.invoke(
            OperationCall("submit", {}, actor, "a" * 32, scope=scope)
        )
        await local.host.close_scope(scope)
    finally:
        await local.aclose()
    assert asking.told == ["permission_denied"]
    asking.told.clear()
    (tmp_path / "undeclared").mkdir()
    local = desk(tmp_path / "undeclared", asking, declared=False)
    await opened(local)
    try:
        await sweep(local, "only")
    finally:
        await local.aclose()
    assert asking.told == ["not_declared"]


@pytest.mark.parametrize("grouped", [False, True, "admitting"])
async def test_a_databricks_job_asks_the_pinned_roster(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
    grouped: bool | str,
) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")
    people: dict[str, Any] = dict(identities())
    if grouped:
        marked = {"admit": True} if grouped == "admitting" else {}
        people["groupRoles"] = [{"group": "123456", "roles": ["worker"], **marked}]
    stores = {
        "schema": "batten_store",
        "components": ["permissions", "audit", "identity"],
        "sharesApplicationData": True,
    }
    declared = {"hooks": ["submit"], "people": PEOPLE, "stores": stores}
    archive, directory, approval = build(tmp_path, JOBS, people, declared)
    deployment = load(directory, archive, approval)
    asking = Asking(USER, OTHER, SP)
    (tmp_path / "audit").mkdir()
    log = LocalObservations(tmp_path / "audit", deployment.artifact.id, timeout_ms=5000)
    database = new_database(True)
    conninfo = pg_server.conninfo(LOGIN, database)
    async with store_family(deployment, conninfo, None) as family:
        log.durable = durable_audit(deployment, family)
        given = DatabricksBindings(
            hooks={"submit": asking.hook},
            jobs_api=object(),
            jobs_task=lambda _name, _function: {},
        )
        live = with_ledger(given, family, LedgerKeys(b"k" * 32))
        assert live is not None

        async def run() -> OperationOutcome:
            request = JobRequest("submit", {}, "r1")
            return await run_job(deployment, Provider(), log, request, live, family)

        with pytest.raises(PermissionsError, match="permission_pending"):
            await run()
        ledger: Any = live.ledger
        await approve(ledger, deployment)
        assert (await run()).status == "succeeded"
    await log.aclose()
    # A group's roles need the person's own token, so they can only be missing here.
    # Whether a group admits somebody off the roster cannot be known here either, and a job must
    # not read that as "not admitted". The service principal is nobody's answer.
    off = "not_known" if grouped == "admitting" else None
    known = Person(USER, frozenset({"member"}), not grouped)
    assert asking.told == [known, off, None]
    with psycopg.connect(pg_server.conninfo("postgres", database)) as db:
        rows = db.execute(
            q("SELECT * FROM batten_store.audit_events ORDER BY seq")
        ).fetchall()
    asked = [row for row in rows if FRAME in row]
    assert len(asked) == 6
    for private in ("member", USER, OTHER):
        assert private not in str(asked)
