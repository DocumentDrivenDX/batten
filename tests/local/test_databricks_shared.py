"""A deployment declares a shared table installation (SD-035 3.7) with `"identity": "shared"`
in the data binding. The key comes from the environment only, and the two go together."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.contracts import Actor
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._environment import identity_key_from_environment
from batten.hosting.databricks._relational import (
    HOSTED,
    DataBinding,
    binding_settings,
    data_binding,
)
from batten.hosting.databricks._signed import signed_person
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.hosting.invited import Guest, Guests
from batten.umf_postgres.signing import encode
from table_deployment import ANA, BEN, CAM, SUBJECTS, table_deployment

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


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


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
    identities = DatabricksIdentities(deployment, None)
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
    identities = DatabricksIdentities(deployment, None)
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
