import json
import socket

import pytest
from batten.hosting.local import load_profile
from batten.network.egress import EgressError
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
        {"egress": {"allow_private_hosts": "yes"}},
        {"egress": {"approved_hosts": "a.example.com"}},
        {"egress": {"secret_hosts": ["a"]}},
        {"egress": {"secret_hosts": {"p": "a.example.com"}}},
        {"egress": {"public_fetch": ["pages"]}},
        {"egress": {"public_fetch": {"pages": 0}}},
        {"egress": {"public_fetch": {"pages": True}}},
    ],
)
def test_invalid_profiles_are_refused(tmp_path, document):
    with pytest.raises(ValueError):
        load_profile([write(tmp_path / "a.json", document)])


def test_the_operator_approves_the_public_fetch_connection_with_its_rate(tmp_path):
    profile = load_profile([
        write(tmp_path / "a.json", {"egress": {"public_fetch": {"pages": 30}}})
    ])
    assert profile.egress is not None
    assert profile.egress.caps.public_fetch == {"pages": 30}
    assert profile.egress.caps.approved_hosts == frozenset()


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


async def test_a_permissions_section_default_allows_and_logs(tmp_path, caplog):
    from batten.contracts import ArtifactRef
    from batten.hosting.local import PermissionsProfile, bind_permissions
    from batten.permissions import LOCAL_POLICY, Ledger
    from batten.permissions.sqlite import SqliteEventStore

    ledger_path = tmp_path / "ledger.sqlite3"
    profile = load_profile([
        write(
            tmp_path / "p.json",
            {"permissions": {"mode": "default-allow", "ledger": str(ledger_path)}},
        )
    ])
    assert profile.permissions == PermissionsProfile(ledger_path)
    settings = {
        "connections": [
            {"id": "crm", "host": "api.example.com", "methods": ["GET"]},
        ]
    }
    with caplog.at_level("WARNING", logger="batten.permissions"):
        binding = await bind_permissions(profile, ArtifactRef("desk", "d1"), settings)
    assert binding is not None
    assert binding.grants.status("egress/host/api.example.com") == "approved"
    assert any("default allow" in r.message for r in caplog.records)
    again = Ledger(SqliteEventStore(ledger_path), LOCAL_POLICY)
    assert await again.verify()
    assert {e.actor for e in await again.events() if e.kind == "decided"} == {
        "local-default"
    }


async def test_bind_permissions_grants_the_bound_browser_hosts(tmp_path):
    from batten.contracts import ArtifactRef
    from batten.hosting.local import bind_permissions

    section = {"mode": "default-allow", "ledger": str(tmp_path / "ledger.sqlite3")}
    profile = load_profile([write(tmp_path / "p.json", {"permissions": section})])
    binding = await bind_permissions(
        profile,
        ArtifactRef("desk", "d1"),
        {"browser": {"sources": [{"id": "brand"}]}},
        {"brand": ["brand.example.com"]},
    )
    assert binding is not None
    (item,) = binding.grants.items
    assert item.params["hosts"] == ["brand.example.com"]


async def test_no_permissions_section_binds_no_ledger(tmp_path):
    from batten.contracts import ArtifactRef
    from batten.hosting.local import bind_permissions

    profile = load_profile([write(tmp_path / "a.json", {})])
    assert await bind_permissions(profile, ArtifactRef("desk", "d1"), {}) is None


@pytest.mark.parametrize(
    "section",
    [
        {"mode": "default-allow"},
        {"mode": "default-allow", "ledger": "relative.db"},
        {"mode": "approve-all", "ledger": "/x/l.db"},
        {"mode": "default-allow", "ledger": "/x/l.db", "approver": "me"},
    ],
)
def test_a_bad_permissions_section_is_refused(tmp_path, section):
    with pytest.raises(ValueError):
        load_profile([write(tmp_path / "a.json", {"permissions": section})])


async def test_private_hosts_are_off_unless_the_operator_allows_them(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda name, port, type: [(socket.AF_INET, type, 6, "", ("10.0.0.5", port))],
    )

    def unreachable(address, timeout):
        raise OSError("down")

    monkeypatch.setattr(socket, "create_connection", unreachable)
    off = load_profile([write(tmp_path / "a.json", {"egress": {}})])
    on = load_profile([
        write(tmp_path / "b.json", {"egress": {"allow_private_hosts": True}})
    ])
    assert off.egress is not None and on.egress is not None
    codes = []
    for binding in (off.egress, on.egress):
        with pytest.raises(EgressError) as error:
            await binding.transport.send(
                host="api.example.com",
                method="GET",
                target="/",
                headers={},
                body=None,
                timeout_ms=500,
                max_bytes=10,
            )
        codes.append(error.value.code)
    assert codes == ["egress_refused", "egress_failed"]
