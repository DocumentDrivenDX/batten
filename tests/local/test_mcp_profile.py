"""The `databricks-apps-mcp` profile (ADR-027): its lock, and which lock a deployment pins."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from batten.hosting.databricks import _declared, _deployment, _lock


def test_the_mcp_profile_is_the_apps_profile_plus_the_mcp_server() -> None:
    apps = _lock.load("databricks-apps")
    mcp = _lock.load("databricks-apps-mcp")
    added = {e["name"] for e in mcp["distributions"]} - {
        e["name"] for e in apps["distributions"]
    }
    assert {"mcp", "mcp-types"} <= added
    assert "novirhyza-batten-mcp" in mcp["own"]
    assert "novirhyza-batten-mcp" not in apps["own"]
    assert not {"mini-racer", "nodejs-wheel"} & {
        e["name"] for e in mcp["distributions"]
    }


def test_a_deployment_pins_either_apps_lock_and_no_other() -> None:
    for profile in ("databricks-apps", "databricks-apps-mcp"):
        cohort = _deployment.installed_cohort(profile)
        assert _deployment.cohort_profile(cohort) == profile
        _deployment.check_cohort(cohort)
    other = _deployment.installed_cohort("databricks-operator")
    assert _deployment.cohort_profile(other) is None
    with pytest.raises(ValueError, match="unsupported Databricks host profile"):
        _deployment.check_cohort(other)


def test_the_mcp_server_is_installed_only_where_the_deployment_pins_its_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install = tmp_path / "requirements.txt"
    install.write_text("fabricated\n")
    pinned = _declared.Install(install, hashlib.sha256(b"fabricated\n").hexdigest())
    monkeypatch.setattr(
        _deployment, "installed", lambda: _deployment.locked("databricks-apps-mcp")
    )
    _deployment.check_installed((), pinned, "databricks-apps-mcp")
    with pytest.raises(
        ValueError, match=r"databricks-apps lock: .*mcp 2\.4\.0 \(locked absent\)"
    ):
        _deployment.check_installed((), pinned, "databricks-apps")
    monkeypatch.setattr(_deployment, "installed", lambda: _deployment.locked())
    with pytest.raises(
        ValueError, match=r"databricks-apps-mcp lock: .*mcp absent \(locked 2\.4\.0\)"
    ):
        _deployment.check_installed((), pinned, "databricks-apps-mcp")
