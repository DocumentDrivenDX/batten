"""Who a call on a shared installation is signed for (SD-035 3.3)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

import pytest
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.signing import (
    batch_identity,
    check_shared,
    decode,
    encode,
    fingerprint,
    identity_signer,
    person,
)

KEY = bytes(range(32))


def test_group_roles_are_refused_until_groups_are_signed() -> None:
    """A UMF release that admits group rules on the shared profile must not be served
    until the host signs groups (SD-035 3.9)."""
    check_shared({"groupRoles": {}})
    with pytest.raises(ValueError, match="signed groups are not built"):
        check_shared({"groupRoles": {"reviewers": "notebook_reviewers"}})


def test_a_person_is_signed_by_permanent_id_with_roles_and_no_groups() -> None:
    signed = person("workspace-user:42", ["member", "admin", "member"])
    assert (signed.kind, signed.subject) == ("person", "workspace-user:42")
    assert signed.roles == ("admin", "member")
    assert signed.groups == ()
    assert person("invited:" + "a" * 32, []).subject == "invited:" + "a" * 32
    for subject in ("user:ana@example.org", "workspace-user:", "invited:AB"):
        with pytest.raises(ValueError, match="permanent id"):
            person(subject, [])
    assert (batch_identity().kind, batch_identity().subject) == ("batch", "application")


def test_the_signer_comes_from_the_secret_without_echoing_it() -> None:
    secret = encode("k1", KEY)
    signer, shown = identity_signer(secret)
    assert (signer.key_id, signer.key, shown) == ("k1", KEY, fingerprint(KEY))
    assert decode(secret + "\n") == ("k1", KEY)
    with pytest.raises(ValueError) as refused:
        identity_signer(secret[:-1])
    assert secret[:-1] not in str(refused.value)


def test_a_key_and_who_each_call_is_for_go_together() -> None:
    signer, _ = identity_signer(encode("k1", KEY))
    connection = cast(Any, None)
    with pytest.raises(ValueError, match="go together"):
        HostedTables(
            connection, Path("m.json"), cast(Any, None), os.urandom(64), signer=signer
        )
    with pytest.raises(ValueError, match="go together"):
        HostedTables(
            connection,
            Path("m.json"),
            cast(Any, None),
            os.urandom(64),
            identify=lambda _: None,
        )
