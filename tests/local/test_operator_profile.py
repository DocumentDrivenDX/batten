"""The operator profile (ADR-025): its own lock, chosen by the command, never the App's."""

from __future__ import annotations

import hashlib
from pathlib import Path

import host_locks
import pytest
from batten.hosting.databricks import _declared, _deployment, _lock
from batten.hosting.databricks._data_commands import data_commands

APPS, OPERATOR = _deployment.LOCK, _deployment.OPERATOR
OPERATOR_ONLY = {"umf-migration-runtime"}
APP = _declared.Wheel("example-app", "1.0", "a" * 64)


def exact(profile: str) -> _lock.Installed:
    """Batten's own from PyPI and the lock's Linux set, as pip installs them."""
    lock = _lock.load(profile)
    linux = "linux-x86_64-py3.11"
    own = dict.fromkeys(lock["own"], "0.1.0")
    return _lock.Installed(linux, {**(_lock.expected(lock, linux) or {}), **own})


def declared() -> tuple[_declared.Wheel, ...]:
    return (APP,)


def test_the_operator_lock_is_the_apps_lock_and_the_migration_runtime() -> None:
    apps = {e["name"]: e["version"] for e in _lock.load(APPS)["distributions"]}
    operator = _lock.load(OPERATOR)
    found = {e["name"]: e["version"] for e in operator["distributions"]}
    assert {k: v for k, v in found.items() if k in apps} == apps
    assert set(found) - set(apps) == OPERATOR_ONLY
    assert set(operator["targets"]) == {
        "linux-x86_64-py3.11",
        "linux-aarch64-py3.11",
        "darwin-arm64-py3.11",
    }
    assert all(
        e["targets"] == list(operator["targets"]) for e in operator["distributions"]
    )
    (runtime,) = (
        e for e in operator["distributions"] if e["name"] == "umf-migration-runtime"
    )
    assert runtime["hashes"] == [f"sha256:{host_locks.UMF_RUNTIME.sha256}"]


def test_the_apps_lock_does_not_hold_the_migration_runtime() -> None:
    names = {e["name"] for e in _lock.load(APPS)["distributions"]}
    assert not names & OPERATOR_ONLY


def test_an_operator_environment_passes_without_the_application_and_install_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_deployment, "installed", lambda: exact(OPERATOR))
    _deployment.check_installed(declared(), None, OPERATOR)


def test_the_application_wheel_is_refused_in_the_operator_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = exact(OPERATOR)
    with_app = _lock.Installed(
        found.target,
        {**found.distributions, APP.name: APP.version},
        frozenset({APP.name}),
        archives={APP.name: APP.sha256},
    )
    monkeypatch.setattr(_deployment, "installed", lambda: with_app)
    with pytest.raises(
        ValueError,
        match=r"databricks-operator lock: example-app 1\.0 \(locked absent\), "
        r"example-app installed from a file that is not declared",
    ):
        _deployment.check_installed(declared(), None, OPERATOR)


def test_the_app_refuses_an_operator_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install = tmp_path / "requirements.txt"
    install.write_text("fabricated\n")
    pinned = _declared.Install(install, hashlib.sha256(b"fabricated\n").hexdigest())
    monkeypatch.setattr(_deployment, "installed", lambda: exact(OPERATOR))
    with pytest.raises(
        ValueError, match=r"databricks-apps lock: .*umf-migration-runtime"
    ):
        _deployment.check_installed((), pinned)


def test_the_operator_refuses_an_apps_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_deployment, "installed", lambda: exact(APPS))
    with pytest.raises(
        ValueError, match=r"databricks-operator lock: umf-migration-runtime absent"
    ):
        _deployment.check_installed(declared(), None, OPERATOR)


def test_the_operator_lock_admits_the_mac_and_the_apps_lock_does_not() -> None:
    mac = "darwin-arm64-py3.11"
    for profile, admitted in ((OPERATOR, True), (APPS, False)):
        lock = _lock.load(profile)
        found = _lock.Installed(
            mac,
            {
                **(_lock.expected(lock, mac) or {}),
                **dict.fromkeys(lock["own"], "0.1.0"),
            },
        )
        refused = f"{mac} is not a locked target" in _lock.differences(lock, found)
        assert refused is not admitted


def test_the_operator_install_file_leaves_out_the_application_wheel(
    tmp_path: Path,
) -> None:
    for name in (
        "novirhyza_batten-0.1.0-py3-none-any.whl",
        "example_app-1.0-py3-none-any.whl",
    ):
        (tmp_path / name).write_bytes(name.encode())
    operator = host_locks.install_file(_lock.load(OPERATOR), tmp_path)
    apps = host_locks.install_file(_lock.load(APPS), tmp_path)
    assert "./wheels/novirhyza_batten-0.1.0" in operator
    assert "example_app" not in operator
    assert "./wheels/example_app-1.0" in apps
    assert "umf-migration-runtime==0.10.24" in operator


def test_table_commands_check_the_profile_they_are_given() -> None:
    seen: list[str] = []

    def admit(_bundle: Path, _deployment_folder: Path) -> _deployment.Deployment:
        seen.append("apps")
        raise ValueError("stop")

    def operator(_bundle: Path, _deployment_folder: Path) -> _deployment.Deployment:
        seen.append("operator")
        raise ValueError("stop")

    commands = data_commands(admit, operator)
    common = ["bundle.bab", "deployment"]
    commands["lakebase-probe"](common)
    commands["tables-migrate"]([*common, "--login=app", "--grant-batch"])
    commands["tables-prepare"]([
        *common,
        "--configuration=c",
        "--prepared-migration=m",
        "--binding=b",
    ])
    assert seen == ["apps", "operator", "operator"]


def test_the_table_commands_need_an_operator_profile_named() -> None:
    def admit(_bundle: Path, _deployment_folder: Path) -> _deployment.Deployment:
        raise ValueError("stop")

    with pytest.raises(TypeError):
        data_commands(admit)  # ty: ignore[missing-argument]  # the omission under test
