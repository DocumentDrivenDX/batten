import hashlib
from pathlib import Path
from typing import Any

import pytest
from batten.hosting.databricks import _deployment, _lock
from prepare_databricks_app import prepare
from test_databricks_jobs_deployment import build, identities
from test_host_locks import LINUX, LOCK, OWN

APP = _lock.Wheel("example-app", "1.0", "a" * 64)


def with_app(**changes: Any) -> _lock.Installed:
    have = {"alpha": "1.0", "beta": "2.0", **OWN, "example-app": "1.0"}
    fields: dict[str, Any] = {
        "direct": frozenset({*OWN, "example-app"}),
        "archives": {"example-app": "a" * 64},
        **changes,
    }
    return _lock.Installed(LINUX, have, **fields)


def test_the_declared_application_wheel_is_admitted_beside_the_lock() -> None:
    assert _lock.differences(LOCK, with_app(), APP) == []


def test_an_application_wheel_without_a_declaration_is_refused() -> None:
    assert _lock.differences(LOCK, with_app()) == [
        "example-app 1.0 (locked absent)",
        "example-app installed from a direct URL",
    ]


def test_an_application_wheel_with_another_hash_or_from_an_index_is_refused() -> None:
    other = with_app(archives={"example-app": "b" * 64})
    index = with_app(direct=frozenset(OWN), archives={})
    refused = ["example-app was not installed from the declared wheel"]
    assert _lock.differences(LOCK, other, APP) == refused
    assert _lock.differences(LOCK, index, APP) == refused


def test_a_declared_wheel_admits_its_own_version_and_nothing_else() -> None:
    moved = _lock.Wheel("example-app", "2.0", "a" * 64)
    assert _lock.differences(LOCK, with_app(), moved) == [
        "example-app 1.0 (locked 2.0)"
    ]
    found = with_app()
    extra = _lock.Installed(
        LINUX,
        {**found.distributions, "six": "1.17.0"},
        found.direct,
        (),
        found.archives,
    )
    assert _lock.differences(LOCK, extra, APP) == ["six 1.17.0 (locked absent)"]


@pytest.mark.parametrize("name", ["alpha", "novirhyza-batten"])
def test_a_declared_wheel_cannot_replace_a_locked_distribution(name: str) -> None:
    wheel = _lock.Wheel(name, "9.0", "a" * 64)
    assert _lock.differences(LOCK, with_app(), wheel) == [
        f"the application wheel {name} is a locked distribution"
    ]


@pytest.mark.parametrize(
    ("raw", "found"),
    [
        (
            '{"url": "file:///w.whl", "archive_info": {"hashes": {"sha256": "ab"}}}',
            "ab",
        ),
        ('{"url": "file:///w.whl", "archive_info": {"hash": "sha256=cd"}}', "cd"),
        ('{"url": "file:///w.whl", "archive_info": {}}', None),
        ('{"url": "file:///w", "dir_info": {}}', None),
        ("not json", None),
    ],
)
def test_the_archive_hash_is_read_from_direct_url(raw: str, found: str | None) -> None:
    assert _lock.archive_sha256(raw) == found


@pytest.mark.parametrize(
    "value",
    [
        {"name": "Example_App", "version": "1.0", "sha256": "a" * 64},
        {"name": "example-app", "version": "1 0", "sha256": "a" * 64},
        {"name": "example-app", "version": "1.0", "sha256": "A" * 64},
        {"name": "example-app", "version": "1.0"},
        {"name": "example-app", "version": "1.0", "sha256": "a" * 64, "url": "x"},
    ],
)
def test_a_malformed_wheel_declaration_is_refused(value: object) -> None:
    with pytest.raises(ValueError):
        _deployment.declared_wheel(value)


def test_the_preparation_declares_the_wheel_and_only_the_host_start_checks_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "prepare_databricks_app.compile_install_statements",
        lambda _command: ["SELECT 1"],
    )
    wheel = tmp_path / "example_app-1.0-py3-none-any.whl"
    wheel.write_bytes(b"fabricated wheel")
    archive, directory, _ = build(tmp_path, None, identities(service=False))
    exact = _deployment.locked()
    building = _lock.Installed(
        exact.target, {**exact.distributions, "umf-codegen": "0.10.24"}
    )
    monkeypatch.setattr(_deployment, "installed", lambda: building)
    approval = prepare(
        archive,
        directory,
        directory / "identities.json",
        "postgres:example/app",
        wheel=wheel,
    )
    deployment = _deployment.load(directory, archive, approval)
    declared = _lock.Wheel(
        "example-app", "1.0", hashlib.sha256(b"fabricated wheel").hexdigest()
    )
    assert deployment.wheel == declared
    with pytest.raises(ValueError, match="dependency_unapproved: .*umf-codegen"):
        _deployment.check_installed(deployment.wheel)
    running = _lock.Installed(
        exact.target,
        {**exact.distributions, "example-app": "1.0"},
        frozenset({"example-app"}),
        archives={"example-app": declared.sha256},
    )
    monkeypatch.setattr(_deployment, "installed", lambda: running)
    _deployment.check_installed(deployment.wheel)
    with pytest.raises(ValueError, match="dependency_unapproved: .*example-app"):
        _deployment.check_installed(None)
