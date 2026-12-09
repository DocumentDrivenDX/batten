"""A worker reply with a wrong-typed member is a ValueError, never a host fault."""

from __future__ import annotations

import pytest
from batten.umf_postgres.local._effects import parse_reply
from test_multirow import reply

RECORDS = {"week": {"fields": ["id", "state"], "key": "id"}}


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": ["set"], "record": "week", "key": "w1", "values": {"state": "x"}},
        {"kind": "set", "record": ["week"], "key": "w1", "values": {"state": "x"}},
        {
            "kind": "set",
            "record": "week",
            "where": {"eq": [["state"], "x"]},
            "limit": 1,
        },
        {
            "kind": "set",
            "record": "week",
            "where": {"eq": ["state", "x"]},
            "limit": 1,
            "on_limit": ["step"],
        },
    ],
)
def test_wrong_typed_worker_members_are_a_value_error_not_a_host_fault(
    bad: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        parse_reply(reply([bad]), RECORDS, multi=True)
