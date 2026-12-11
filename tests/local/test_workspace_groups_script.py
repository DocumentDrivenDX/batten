"""The group probe's resource names are never built from an unchecked token."""

from __future__ import annotations

import pytest
from workspace_groups import names


def test_a_token_is_six_hex_digits_and_nothing_else() -> None:
    assert names("9c1ae8") == "batten-test-groups-9c1ae8"
    for bad in (
        'x" or displayName pr "',
        "../../x",
        "9C1AE8",
        "9c1ae",
        "9c1ae88",
        "",
        "9c1ae8\n",
    ):
        with pytest.raises(SystemExit, match="six hexadecimal"):
            names(bad)
