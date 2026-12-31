from __future__ import annotations

import json
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

import psycopg
import pytest
from _release import IDENTITY_KEY, MATERIAL, without_tables
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _person_cli, _serving
from batten.hosting.databricks._deployment import Deployment
from batten.hosting.databricks.identity import DatabricksIdentities, Verified
from batten.testing import FakeWorkspace, Me
from batten.umf_postgres.hosted import HostedConnection
from installation_double import marked
from pgsupport import LOGIN, PROVISIONER, PgServer, q
from starlette.testclient import TestClient
from test_databricks_admission import (
    ADMITS,
    NOBODY,
    OTHER,
    STORES,
    WINDOW,
    cohort,
    deploy,
)
from test_databricks_capabilities import Provider
from test_databricks_groups import GROUP

pytestmark = pytest.mark.integration
HOST = "app.example.cloud.databricks.com"
ANA = {"email": "ana@example.org", "user": "11@456"}


class Host:
    def __init__(
        self,
        path: Path,
        server: PgServer,
        database: str,
        workspace: FakeWorkspace | None = None,
    ) -> None:
        self.path, self.server, self.database = path, server, database
        self.workspace = workspace
        self.now, self.worker = 0.0, Provider()
        self.people: dict[str, Verified] = {}
        self.join("11", "ana@example.org", GROUP)

    def join(self, user: str, email: str, *groups: str) -> None:
        self.people[f"tok-{user}"] = (user, email, frozenset(groups))
        if self.workspace is not None:
            self.workspace.add_person(
                f"tok-{user}", Me(user, email, {g: g for g in groups})
            )

    async def verify(self, token: str) -> Verified | None:
        return self.people.get(token)

    def deployment(self, people: dict[str, object] | None = None) -> Deployment:
        stores = {**STORES, "components": ["audit", "identity"]}
        return deploy(self.path, [ADMITS], people or NOBODY, stores=stores)

    @contextmanager
    def instance(
        self, people: dict[str, object] | None = None
    ) -> Generator[TestClient]:
        app = standalone.create_app(
            self.deployment(people),
            self.server.conninfo(LOGIN, self.database),
            f"https://{HOST}",
            self.path / "audit",
            verifier=self.verify,
            host_material=MATERIAL,
            identity_key=IDENTITY_KEY,
        )
        with TestClient(app, base_url=f"https://{HOST}") as client:
            yield client

    def rows(self, operation: str) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.server.conninfo("postgres", self.database)) as db:
            return db.execute(
                q(
                    "SELECT actor, status, frame->'attributes' FROM"
                    " batten_store.audit_events WHERE operation = %s ORDER BY seq"
                ),
                (operation,),
            ).fetchall()


def headers(email: str, user: str) -> dict[str, str]:
    return {
        "x-forwarded-email": email,
        "x-forwarded-user": user,
        "x-forwarded-access-token": f"tok-{user.split('@')[0]}",
        "x-forwarded-host": HOST,
        "origin": f"https://{HOST}",
    }


def run(client: TestClient, who: dict[str, str], key: str = "a" * 32) -> Any:
    return client.post(
        "/api/operations/run",
        json={"inputs": {}, "key": key},
        headers=headers(**who),
    )


@pytest.fixture
def host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> Host:
    found = Host(tmp_path, pg_server, new_database(True))

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Provider, Path]]:
        root = tmp_path / f"root-{len(list(tmp_path.iterdir()))}"
        root.mkdir()
        yield found.worker, root

    without_tables(monkeypatch, _serving, stage)
    monkeypatch.setattr(
        standalone,
        "DatabricksIdentities",
        partial(DatabricksIdentities, clock=lambda: found.now),
    )
    return found


def test_joining_the_group_lets_somebody_in_and_leaving_it_puts_them_out(
    host: Host,
) -> None:
    ben = {"email": "ben@example.org", "user": "22@456"}
    with host.instance() as client:
        assert run(client, ANA).json()["status"] == "succeeded"
        shown = client.get("/api/session", headers=headers(**ANA)).json()["actor"]
        assert (shown["roles"], "key" in shown) == (["worker"], False)
        host.join("22", "ben@example.org", OTHER)
        refused = run(client, ben)
        assert (refused.status_code, refused.json()) == (
            403,
            {"status": "denied", "code": "denied"},
        )
        host.join("22", "ben@example.org", GROUP)
        host.join("11", "ana@example.org", OTHER)
        host.now = WINDOW
        assert run(client, ben).status_code == 200
        assert run(client, ANA).status_code == 403
    assert [c.actor.subject for c in host.worker.calls] == [
        "user:ana@example.org",
        "user:ben@example.org",
    ]
    assert host.rows("identity:admitted") == [
        ("user:ana@example.org", "admitted", {"groups": GROUP}),
        ("user:ben@example.org", "admitted", {"groups": GROUP}),
    ]
    assert [row[1] for row in host.rows("identity:refused")] == [
        "no_admitting_group"
    ] * 2


def test_a_change_whose_caller_left_the_group_while_it_ran_is_uncertain(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = host.worker.invoke

    async def slow(call: OperationCall) -> OperationOutcome:
        host.now += WINDOW
        return await real(call)

    monkeypatch.setattr(host.worker, "invoke", slow)
    with host.instance() as client:
        assert run(client, ANA).json()["status"] == "succeeded"
        host.join("11", "ana@example.org", OTHER)
        ended = run(client, ANA, "b" * 32).json()
        assert (ended["status"], ended["code"]) == ("uncertain", "authority_revoked")


def test_a_login_that_passed_to_somebody_else_stays_shut_until_the_operator_opens_it(
    host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    admin = HostedConnection(host.server.conninfo(PROVISIONER, host.database))
    monkeypatch.setattr(_person_cli, "provisioning_connection", lambda _data: admin)
    marked(monkeypatch)

    def release(*more: str) -> tuple[int, dict[str, Any]]:
        code = _person_cli.person_release_command(
            ["app.bab", "deployment", "ana@example.org", *more],
            lambda *_: host.deployment(),
        )
        out = capsys.readouterr()
        return code, json.loads(out.out) if code == 0 else {"error": out.err}

    assert release()[1]["error"].strip().endswith("no pin for this login")
    with host.instance() as client:
        assert run(client, ANA).status_code == 200
    new = {"email": "ana@example.org", "user": "33@456"}
    host.join("33", "ana@example.org", GROUP)
    with host.instance() as client:
        assert run(client, new).status_code == 403
        assert [row[1] for row in host.rows("identity:refused")] == ["mismatch"]
        code, shown = release()
        assert (code, shown["user_id"], shown["status"]) == (0, "11", "pinned")
        assert shown["first_admitted"] is not None
        assert release("--user-id", "33")[0] == 2
        assert run(client, new).status_code == 403
        assert release("--user-id", "11")[1]["status"] == "released"
        assert run(client, new).status_code == 200
        host.now = WINDOW
        assert run(client, ANA).status_code == 403


def test_somebody_who_leaves_the_roster_stays_pinned(host: Host) -> None:
    named: dict[str, object] = {
        "identityBindings": [
            {"principal": "user:ana@example.org", "subject": "11@456", "key": "ana"}
        ],
        "roles": [{"role": "member", "principals": ["user:ana@example.org"]}],
    }
    with host.instance(named):
        pass
    host.join("33", "ana@example.org", GROUP)
    with host.instance() as client:
        new = {"email": "ana@example.org", "user": "33@456"}
        assert run(client, new).status_code == 403
        assert run(client, ANA).status_code == 200
    assert [row[1] for row in host.rows("identity:refused")] == ["mismatch"]


__all__ = ["cohort"]
