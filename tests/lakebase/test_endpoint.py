"""The endpoint comes from the operator-approved pin; the environment may only agree."""

from __future__ import annotations

import pytest
from batten.lakebase import LakebaseEndpoint, LakebasePin

PIN = LakebasePin("db.example.net", "appdb", "projects/p/branches/b/endpoints/e")
ENV = {
    "PGHOST": "db.example.net",
    "PGDATABASE": "appdb",
    "PGPORT": "5432",
    "PGUSER": "client-1",
    "DATABRICKS_CLIENT_ID": "client-1",
    "ENDPOINT_NAME": "projects/p/branches/b/endpoints/e",
}


def test_the_pinned_values_are_accepted() -> None:
    endpoint = LakebaseEndpoint.from_environment(ENV, pinned=PIN)
    assert (endpoint.host, endpoint.port, endpoint.database, endpoint.user) == (
        "db.example.net",
        5432,
        "appdb",
        "client-1",
    )
    assert endpoint.endpoint == PIN.endpoint


@pytest.mark.parametrize(
    ("change", "name"),
    [
        ({"PGHOST": "other.example.net"}, "PGHOST"),
        ({"PGDATABASE": "other"}, "PGDATABASE"),
        ({"ENDPOINT_NAME": "projects/x/branches/y/endpoints/z"}, "ENDPOINT_NAME"),
        ({"PGPORT": "five"}, "PGPORT"),
        ({"PGUSER": "someone-else"}, "PGUSER"),
        ({"PGPASSWORD": "pw-marker"}, "PGPASSWORD"),
        ({"BATTEN_DATABASE_URL": "postgresql://marker@h/d"}, "BATTEN_DATABASE_URL"),
    ],
)
def test_each_mismatch_is_refused_by_name_and_never_by_value(
    change: dict[str, str], name: str
) -> None:
    with pytest.raises(ValueError, match=name) as refused:
        LakebaseEndpoint.from_environment({**ENV, **change}, pinned=PIN)
    for value in change.values():
        assert value not in str(refused.value)


@pytest.mark.parametrize("name", ["PGHOST", "PGDATABASE", "ENDPOINT_NAME", "PGUSER"])
def test_a_missing_variable_is_refused(name: str) -> None:
    env = {k: v for k, v in ENV.items() if k != name}
    with pytest.raises(ValueError):
        LakebaseEndpoint.from_environment(env, pinned=PIN)
