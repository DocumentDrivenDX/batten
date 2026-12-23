"""Which part of an installed UMF configuration an upgrade may change."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest
from batten.umf_postgres.local import _prepared_tables
from batten.umf_postgres.local.tables import (
    apply_prepared_upgrade,
    describe_prepared_upgrade,
    tolerated_change,
)

INSTALLED: dict[str, Any] = {
    "schema": "example",
    "ownerRole": "example_owner",
    "toleratedFunctions": ["public.hook()"],
}


def test_only_the_lists_that_change_are_shown() -> None:
    assert tolerated_change(INSTALLED, dict(INSTALLED)) == {}
    after = {**INSTALLED, "toleratedExtensions": ["vector"]}
    assert tolerated_change(INSTALLED, after) == {
        "toleratedExtensions": {"add": ["vector"], "remove": []}
    }
    del after["toleratedFunctions"]
    after["toleratedGrantees"] = ["platform_reader"]
    assert tolerated_change(INSTALLED, after) == {
        "toleratedFunctions": {"add": [], "remove": ["public.hook()"]},
        "toleratedGrantees": {"add": ["platform_reader"], "remove": []},
        "toleratedExtensions": {"add": ["vector"], "remove": []},
    }


@pytest.mark.parametrize(
    "more",
    [{"ownerRole": "other_owner"}, {"groupRoles": {}}, {"toleratedRoles": ["a"]}],
    ids=["changed", "added", "unknown-list"],
)
def test_any_other_difference_is_refused(more: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="only the tolerated lists"):
        tolerated_change(
            INSTALLED, {**INSTALLED, "toleratedExtensions": ["vector"], **more}
        )


def bundle(source: str, **lists: list[str]) -> dict[str, Any]:
    return {
        "bundleDigest": f"{source}-{sorted(lists)}",
        "source": {"utf8": source},
        "sourceDigest": source,
        "configurationDigest": "0",
        "configuration": {**INSTALLED, "module": "example", **lists},
    }


@pytest.mark.parametrize("source", ["same", "other"])
def test_a_prepared_migration_changes_the_model_or_a_list(
    source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Batten's own refusal: here UMF accepts whatever the artifact holds."""
    old, new = bundle("same"), bundle(source, toleratedExtensions=["vector"])
    installed = {"bundle": old, "reference": {"headDigest": "head"}, "people": {}}
    selected = {"fromBundleDigest": old["bundleDigest"], "bundle": new}
    applied: list[str] = []

    def apply(*_: Any, **given: Any) -> dict[str, Any]:
        applied.append(given["head"])
        return {"status": "already-applied", "headDigest": "next"}

    for name, stand_in in (
        ("describe_prepared_table_migration", lambda *_, **__: selected),
        ("read_installation", lambda _: installed),
        ("check_binding", lambda given, _: given["configuration"]),
        ("apply_as_owner", apply),
    ):
        monkeypatch.setattr(_prepared_tables, name, stand_in)
    statements: list[str] = []  # the upgrade takes the lock an add takes (SD-033)
    admin = SimpleNamespace(
        transaction=nullcontext, execute=lambda sql, *_: statements.append(sql)
    )
    artifact = b'{"plans": [{"digest": "plan"}]}'

    def upgrade() -> str:
        return apply_prepared_upgrade(
            admin,
            artifact,
            {},
            artifact_digest="artifact",
            approved="plan",
            head="head",
            login="app",
        )

    if source == "same":
        shown = describe_prepared_upgrade(admin, artifact, artifact_digest="artifact")
        assert shown["tolerated"] == {
            "toleratedExtensions": {"add": ["vector"], "remove": []}
        }
        assert upgrade() == "next"
        assert applied == ["head"]
        assert statements == ["SELECT pg_catalog.pg_advisory_xact_lock(1952542053, 1)"]
        return
    with pytest.raises(ValueError, match="not both"):
        describe_prepared_upgrade(admin, artifact, artifact_digest="artifact")
    with pytest.raises(ValueError, match="not both"):
        upgrade()
    assert applied == []
