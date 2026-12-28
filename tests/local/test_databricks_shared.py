from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from approval_desk.operations import DECLARED, ENTITLEMENTS
from batten.contracts import Actor
from batten.hosting.databricks import _deployment, _job_command, _platforms, embedded
from batten.hosting.databricks._documents import digest
from batten.hosting.databricks._environment import identity_key_from_environment
from batten.hosting.databricks._job_command import job_command
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks._relational import (
    HOSTED,
    DataBinding,
    binding_settings,
    data_binding,
)
from batten.hosting.databricks._signed import signed_person
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.hosting.invited import FirstAdmissions, Guest, Guests
from batten.umf_postgres.signing import encode
from job_release import with_jobs
from table_deployment import ANA, BEN, CAM, SUBJECTS, table_deployment
from test_databricks_operations import MAY_CALL

SHARED = DataBinding(HOSTED, shared=True)
STORES = {
    "stores": {
        "schema": "batten_store",
        "components": ["audit", "identity"],
        "sharesApplicationData": True,
    },
    "messaging": [],
}
AUDIT_ONLY = {"stores": {**STORES["stores"], "components": ["audit"]}, "messaging": []}
SECRET = encode("k1", bytes(range(32)))
SHARED_JOBS = SimpleNamespace(jobs="jobs", stores=None, data=SHARED)


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


def test_the_field_is_exact_and_survives_the_round_trip() -> None:
    settings = {"connection": "dsn", "identity": "shared"}
    assert data_binding(HOSTED, settings) == SHARED
    assert binding_settings(SHARED) == settings
    assert not data_binding(HOSTED, {"connection": "dsn"}).shared
    with pytest.raises(ValueError, match="unsupported PostgreSQL binding"):
        data_binding(HOSTED, {"connection": "dsn", "identity": "per-person"})


def test_a_shared_installation_needs_the_stores_that_record_admissions(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="list audit and identity"):
        table_deployment(tmp_path / "none", SHARED)
    with pytest.raises(ValueError, match="list audit and identity"):
        table_deployment(tmp_path / "audit", SHARED, stores=AUDIT_ONLY)
    deployment = table_deployment(tmp_path / "both", SHARED, stores=STORES)[0]
    assert deployment.data.shared


def test_a_shared_installation_takes_the_stores_binding_with_no_other_capability(
    tmp_path: Path,
) -> None:
    lean = {"stores": STORES["stores"]}
    deployment = table_deployment(tmp_path / "shared", SHARED, stores=lean)[0]
    assert deployment.stores is not None and not deployment.composed
    with pytest.raises(ValueError, match="exactly the declared bindings"):
        table_deployment(tmp_path / "per-person", stores=lean)


def test_the_key_and_the_field_go_together_and_the_key_is_never_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = table_deployment(tmp_path / "s", SHARED, stores=STORES)[0]
    per_person = table_deployment(tmp_path / "p")[0]
    monkeypatch.delenv("BATTEN_IDENTITY_KEY", raising=False)
    assert identity_key_from_environment(per_person) is None
    with pytest.raises(ValueError, match="BATTEN_IDENTITY_KEY required"):
        identity_key_from_environment(shared)
    monkeypatch.setenv("BATTEN_IDENTITY_KEY", SECRET)
    assert identity_key_from_environment(shared) == SECRET
    with pytest.raises(ValueError, match="declares no shared installation") as refused:
        identity_key_from_environment(per_person)
    assert SECRET not in str(refused.value)
    monkeypatch.setenv("BATTEN_IDENTITY_KEY", SECRET[:-2])
    with pytest.raises(ValueError) as malformed:
        identity_key_from_environment(shared)
    assert SECRET[:-2] not in str(malformed.value)


def test_a_person_is_signed_by_workspace_user_id_with_their_roles(
    tmp_path: Path,
) -> None:
    deployment = table_deployment(tmp_path, SHARED, stores=STORES)[0]
    identities = DatabricksIdentities(deployment, None, platform=APPS_PLATFORM)
    identities.first_admissions = cast(FirstAdmissions, object())
    identify = signed_person(identities)
    for who in (ANA, BEN, CAM):
        signed = identify(Actor(who, session=SUBJECTS[who]))
        assert (signed.kind, signed.subject, signed.groups) == (
            "person",
            "workspace-user:" + SUBJECTS[who].split("@")[0],
            (),
        )
    assert identify(Actor(ANA, session=SUBJECTS[ANA])).roles == ("member",)
    assert identify(Actor(BEN, session=SUBJECTS[BEN])).roles == ("member", "reviewer")
    assert identify(Actor("user:nobody@example.org", session="9@456")) is None


def test_an_invited_person_is_signed_by_the_id_minted_for_them(tmp_path: Path) -> None:
    deployment = table_deployment(tmp_path, SHARED, stores=STORES)[0]
    identities = DatabricksIdentities(deployment, None, platform=APPS_PLATFORM)
    identities.first_admissions = cast(FirstAdmissions, object())
    held = Guests(60.0, lambda: 0.0)
    key = "invited:" + "e" * 32
    guest = Actor("user:guest@example.org", session="77@456")
    entry = {
        "id": "77@456",
        "key": key,
        "email": "guest@example.org",
        "roles": ["member"],
    }
    held.keep(guest.subject, Guest("77@456", entry, 60.0))
    identities.invited = cast(Any, SimpleNamespace(held=held))
    signed = signed_person(identities)(guest)
    assert (signed.kind, signed.subject, signed.roles, signed.groups) == (
        "person",
        key,
        ("member",),
        (),
    )


__all__ = ["cohort"]


def invited(folder: Path, data: DataBinding) -> Any:
    declared = {
        "invitable": {"reviewer": {"inviters": ["member"], "scopes": ["request"]}},
        "joined": "submit",
    }
    _, archive, _ = table_deployment(
        folder,
        data,
        authorization=None,
        operations=DECLARED,
        may_call={**MAY_CALL, "submit": ["member", "worker"]},
        entitlements={**ENTITLEMENTS, "actions": ["decide", "invite"]},
        job_operations=["submit"],
        stores={**STORES, "invitations": declared},
        **with_jobs("submit"),
    )
    environment = folder / "environment.umf.json"
    document = json.loads(environment.read_text())
    document["extensions"]["batten.environment"]["access"]["invitations"] = {
        "enabled": True,
        "maxLifetimeDays": 7,
        "maxUses": 5,
    }
    environment.write_text(json.dumps(document))
    return _deployment.load(folder, archive, digest(environment.read_bytes()))


def test_invitations_are_allowed_on_shared_tables_and_refused_on_per_person_tables(
    tmp_path: Path,
) -> None:
    allowed = invited(tmp_path / "shared", SHARED)
    assert allowed.invitations is not None
    assert allowed.invitations.allowance is not None
    with pytest.raises(ValueError, match="refused with UMF tables"):
        invited(tmp_path / "per-person", DataBinding(HOSTED))


def stubbed(module: Any, monkeypatch: pytest.MonkeyPatch, admitted: object) -> None:
    for name in dir(module):
        if (
            name.endswith("_from_environment")
            and name != "identity_key_from_environment"
        ):
            monkeypatch.setattr(module, name, lambda *_: None)
    monkeypatch.setattr(module, "admit", lambda *_: admitted)
    monkeypatch.setattr(module, "connection_for", lambda *_, **__: "connection")


def test_a_job_reads_the_key_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stubbed(_job_command, monkeypatch, SHARED_JOBS)
    for name in ("apply", "check_entry", "request_from"):
        monkeypatch.setattr(_job_command, name, lambda *_: None)

    async def principal(*_: object) -> None:
        return None

    monkeypatch.setattr(_job_command, "check_principal", principal)
    monkeypatch.setattr(_job_command, "workspace_user", lambda: "principal")
    given: list[object] = []

    async def execute(*_: object, identity_key: str | None, **__: object) -> int:
        given.append(identity_key)
        return 0

    monkeypatch.setattr(_job_command, "execute_job", execute)
    argv = ["bundle", "deployment", "--function", "submit"]
    monkeypatch.delenv("BATTEN_IDENTITY_KEY", raising=False)
    assert job_command(argv) == 2
    assert "BATTEN_IDENTITY_KEY required" in capsys.readouterr().err
    monkeypatch.setenv("BATTEN_IDENTITY_KEY", SECRET)
    assert job_command(argv) == 0
    assert given == [SECRET]


def test_an_embedded_host_reads_the_key_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stubbed(embedded, monkeypatch, SHARED_JOBS)
    given: list[object] = []

    def construct(_host: object, *arguments: object) -> None:
        given.append(arguments[-1])

    monkeypatch.setattr(embedded.EmbeddedHost, "_setup", construct)
    monkeypatch.setattr(_platforms, "_STARTED", [APPS_PLATFORM])
    monkeypatch.delenv("BATTEN_IDENTITY_KEY", raising=False)
    with pytest.raises(ValueError, match="BATTEN_IDENTITY_KEY required"):
        embedded.EmbeddedHost.from_environment(Path("bundle"), Path("deployment"))
    monkeypatch.setenv("BATTEN_IDENTITY_KEY", SECRET)
    embedded.EmbeddedHost.from_environment(Path("bundle"), Path("deployment"))
    assert given == [SECRET]
