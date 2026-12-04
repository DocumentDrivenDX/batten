import json

import pytest
from batten.hosting.local import load_profile
from batten.secrets.databricks import DatabricksScopeSource


def write(path, data):
    path.write_text(json.dumps(data))
    return path


async def test_layers_merge_later_wins_and_build_bindings(tmp_path):
    secrets = tmp_path / "run"
    secrets.mkdir()
    (secrets / "crm-token").write_text("fabricated-profile-value\n")
    base = write(
        tmp_path / "base.json",
        {
            "secrets": {"directory": str(secrets), "purposes": {"crm-api": "wrong"}},
            "egress": {
                "timeout_ms": 9000,
                "approved_hosts": ["api.example.com"],
                "secret_hosts": {"crm-api": ["api.example.com"]},
            },
        },
    )
    site = write(
        tmp_path / "site.json",
        {
            "secrets": {"purposes": {"crm-api": "crm-token"}},
            "egress": {"timeout_ms": 2000},
        },
    )
    profile = load_profile([base, site])
    assert profile.secrets is not None and profile.egress is not None
    assert profile.secrets.bindings == {"crm-api": "crm-token"}
    assert await profile.secrets.source.read("crm-token") == "fabricated-profile-value"
    caps = profile.egress.caps
    assert caps.timeout_ms == 2000
    assert caps.approved_hosts == frozenset({"api.example.com"})
    assert caps.secret_hosts == {"crm-api": frozenset({"api.example.com"})}


def test_empty_profile_binds_nothing(tmp_path):
    profile = load_profile([write(tmp_path / "a.json", {})])
    assert profile.secrets is None and profile.egress is None


@pytest.mark.parametrize(
    ("document", "field"),
    [
        ({"storage": {}}, "storage"),
        ({"secrets": {"directory": "/x", "token": "abc"}}, "secrets.token"),
        ({"egress": {"proxy": "p"}}, "egress.proxy"),
    ],
)
def test_unknown_fields_are_named_without_values(tmp_path, document, field):
    with pytest.raises(ValueError) as error:
        load_profile([write(tmp_path / "a.json", document)])
    assert field in str(error.value)
    assert "abc" not in str(error.value)


@pytest.mark.parametrize(
    "document",
    [
        {"secrets": {"purposes": {}}},
        {"secrets": {"directory": "relative", "purposes": {}}},
        {"secrets": {"directory": "/x", "databricks_scope": "s"}},
        {"secrets": {"databricks_scope": "s"}},
        {"secrets": {"directory": "/x", "purposes": {"a": 1}}},
        {"egress": {"timeout_ms": 0}},
        {"egress": {"approved_hosts": "a.example.com"}},
        {"egress": {"secret_hosts": ["a"]}},
        {"egress": {"secret_hosts": {"p": "a.example.com"}}},
    ],
)
def test_invalid_profiles_are_refused(tmp_path, document):
    with pytest.raises(ValueError):
        load_profile([write(tmp_path / "a.json", document)])


def test_unreadable_layer_names_the_file_only(tmp_path):
    bad = tmp_path / "broken.json"
    bad.write_text("{ nope")
    with pytest.raises(ValueError, match="broken.json"):
        load_profile([bad])


async def test_databricks_scope_source_via_injected_client(tmp_path):
    seen = []
    values = {("prod", "crm-token"): "fabricated-scope-value"}

    def get(scope, key):
        seen.append((scope, key))
        return values.get((scope, key))

    path = write(
        tmp_path / "db.json",
        {"secrets": {"databricks_scope": "prod", "purposes": {"crm-api": "crm-token"}}},
    )
    binding = load_profile([path], databricks_get=get).secrets
    assert binding is not None
    source = binding.source
    assert await source.read("crm-token") == "fabricated-scope-value"
    assert await source.read("missing") is None
    assert await source.read("../x") is None and ("prod", "../x") not in seen
    with pytest.raises(ValueError):
        DatabricksScopeSource("bad scope!", get)
