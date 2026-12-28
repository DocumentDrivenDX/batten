"""SD-042: the map of installed people carries each person's permanent id and login."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.contracts import InstalledPerson
from batten.hosting.local._fixture_ids import fixture_id
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.signing import encode, identity_signer

ROLES = {"user:ana@example.org": "app_ana", "user:ben@example.org": "app_ben"}


def tables(added: dict[str, str], *, signed: bool = False) -> HostedTables:
    signer = identity_signer(encode("k1", bytes(32)))[0] if signed else None
    found = HostedTables(
        cast(HostedConnection, SimpleNamespace()),
        Path("model"),
        cast(Any, None),
        os.urandom(64),
        signer=signer,
        identify=(lambda actor: None) if signed else None,
    )
    found.metadata = {"people": ROLES}
    found.added = added
    return found


def test_a_roster_person_and_an_added_person_each_get_their_workspace_id() -> None:
    found = tables({"user:ben@example.org": "22"}).installed({
        "user:ana@example.org": "11"
    })
    assert found == {
        "app_ana": InstalledPerson("workspace-user:11", "user:ana@example.org"),
        "app_ben": InstalledPerson("workspace-user:22", "user:ben@example.org"),
    }


def test_the_roster_wins_over_an_added_row_and_nobody_unnamed_starts() -> None:
    found = tables({"user:ana@example.org": "99", "user:ben@example.org": "22"})
    assert (
        found.installed({"user:ana@example.org": "11"})["app_ana"].id
        == "workspace-user:11"
    )
    with pytest.raises(ValueError, match="neither the roster nor the added"):
        tables({}).installed({"user:ana@example.org": "11"})


def test_a_shared_installation_has_no_installed_people() -> None:
    assert tables({}, signed=True).installed({"user:ana@example.org": "11"}) == {}


def test_a_fixture_person_has_the_same_development_id_everywhere() -> None:
    assert fixture_id("alex") == fixture_id("alex") != fixture_id("blake")
    assert fixture_id("alex").startswith("local:") and len(fixture_id("alex")) == 38
