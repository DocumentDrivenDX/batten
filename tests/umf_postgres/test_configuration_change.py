"""Which part of an installed UMF configuration an upgrade may change."""

from __future__ import annotations

from typing import Any

import pytest
from batten.umf_postgres.local.tables import tolerated_change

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
