import dataclasses
import hashlib
import json
from pathlib import Path

import host_locks
import pytest
import wheel_records
from batten.hosting.databricks import _declared, _deployment, _environment, _lock
from batten.hosting.databricks._preparation import prepare
from test_databricks_jobs_deployment import build, identities
from test_host_locks import LOCK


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
        [{"name": "Example_App", "version": "1.0", "sha256": "a" * 64}],
        [{"name": "example-app", "version": "1 0", "sha256": "a" * 64}],
        [{"name": "example-app", "version": "1.0", "sha256": "A" * 64}],
        [{"name": "example-app", "version": "1.0"}],
        [{"name": "example-app", "version": "1.0", "sha256": "a" * 64, "url": "x"}],
        [{"name": "example-app", "version": "1.0", "sha256": "a" * 64}] * 2,
        [],
        {"name": "example-app", "version": "1.0", "sha256": "a" * 64},
    ],
)
def test_a_malformed_wheel_declaration_is_refused(value: object) -> None:
    with pytest.raises(ValueError):
        _declared.declared_wheels(value)


def test_the_preparation_declares_the_wheels_and_only_the_host_start_checks_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preparation writes the App's install file and pins it beside the wheels."""
    monkeypatch.setattr(
        "batten.hosting.databricks._preparation.compile_install_statements",
        lambda _command: ["SELECT 1"],
    )
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    (wheels / "example_app-1.0-py3-none-any.whl").write_bytes(b"fabricated wheel")
    archive, directory, _ = build(tmp_path, None, identities(service=False))
    exact = _deployment.locked()
    building = _lock.Installed(
        exact.target, {**exact.distributions, "stray-package": "1.0"}
    )
    monkeypatch.setattr(_deployment, "installed", lambda: building)
    approval = prepare(
        archive,
        directory,
        directory / "identities.json",
        "postgres:example/app",
        wheels=wheels,
        source=tmp_path,
        authors=("user:author@example.invalid",),
    )
    deployment = _deployment.load(directory, archive, approval)
    declared = _declared.Wheel(
        "example-app", "1.0", hashlib.sha256(b"fabricated wheel").hexdigest()
    )
    assert deployment.wheels == (declared,)
    install = tmp_path / "requirements.txt"
    assert install.read_text() == host_locks.install_file(
        _lock.load("databricks-apps"), wheels
    )
    assert deployment.install is not None
    assert deployment.install.path.resolve() == install.resolve()
    assert deployment.install.sha256 == hashlib.sha256(install.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="dependency_unapproved: .*stray-package"):
        _deployment.check_installed(deployment.wheels, deployment.install)
    running = _lock.Installed(
        exact.target,
        {**exact.distributions, "example-app": "1.0"},
        frozenset({"example-app"}),
        archives={"example-app": declared.sha256},
    )
    monkeypatch.setattr(_deployment, "installed", lambda: running)
    _deployment.check_installed(deployment.wheels, deployment.install)
    with pytest.raises(ValueError, match="dependency_unapproved: .*example-app"):
        _deployment.check_installed((), deployment.install)
    install.write_text(install.read_text() + "six==1.17.0\n")
    with pytest.raises(ValueError, match="is not the declared install file"):
        _deployment.check_installed(deployment.wheels, deployment.install)
    install.unlink()
    with pytest.raises(ValueError, match="declared install file .* is missing"):
        _deployment.check_installed(deployment.wheels, deployment.install)


def test_the_preparation_declares_the_install_file_without_wheels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, directory, approval = build(tmp_path, None, identities(service=False))
    deployment = _deployment.load(directory, archive, approval)
    install = tmp_path / "requirements.txt"
    lines = install.read_text().splitlines()
    assert lines[:2] == ["--only-binary :all:", "--require-hashes"]
    assert f"novirhyza-batten-local==0.1.0 --hash=sha256:{'0' * 64}" in lines
    assert deployment.wheels == ()
    assert deployment.install is not None
    assert deployment.install.path.resolve() == install.resolve()
    assert deployment.install.sha256 == hashlib.sha256(install.read_bytes()).hexdigest()
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)
    _deployment.check_installed(deployment.wheels, deployment.install)


def test_admit_refuses_a_deployment_that_declares_no_install_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, directory, approval = build(tmp_path, None, identities(service=False))
    loaded = _deployment.load(directory, archive, approval)
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)
    monkeypatch.setenv("BATTEN_ENVIRONMENT_SHA256", approval)
    monkeypatch.setenv("BATTEN_POSTGRES_RESOURCE", loaded.resource)
    assert _environment.admit(archive, directory) is not None
    undeclared = dataclasses.replace(loaded, install=None)
    monkeypatch.setattr(_environment, "load", lambda *_args: undeclared)
    with pytest.raises(ValueError, match="the deployment declares no install file"):
        _environment.admit(archive, directory)


@pytest.mark.parametrize(
    "value",
    [
        {"path": "/abs/requirements.txt", "sha256": "a" * 64},
        {"path": "requirements.txt", "sha256": "A" * 64},
        {"path": "requirements.txt"},
        {"path": "a b.txt", "sha256": "a" * 64},
        "requirements.txt",
    ],
)
def test_a_malformed_install_declaration_is_refused(value: object) -> None:
    with pytest.raises(ValueError, match="unsupported install file declaration"):
        _declared.declared_install(value, Path("."))


def test_the_lock_digests_each_locked_wheel_record() -> None:
    record = "alpha/__init__.py,sha256=aa,0\nalpha-1.0.dist-info/METADATA,sha256=bb,9\nalpha-1.0.dist-info/RECORD,,\n"
    installed = (
        record
        + "alpha/__pycache__/__init__.cpython-311.pyc,sha256=cc,9\n"
        + "alpha-1.0.dist-info/INSTALLER,sha256=dd,4\n"
        + "../../../bin/alpha,sha256=ee,9\n"
    )
    entries = [
        (line.split(",")[0], line.split(",")[1]) for line in installed.splitlines()
    ]
    assert wheel_records.record_digest(record) == _lock.manifest(entries)
    lock = json.loads(json.dumps(LOCK))
    wheel_records.annotate(lock, LOCK["own"], lambda _n, _v, _h: [record, record])
    assert [entry["records"] for entry in lock["distributions"]] == [
        [wheel_records.record_digest(record)]
    ] * 2
    with pytest.raises(SystemExit, match="no locked wheel of alpha 1.0"):
        wheel_records.annotate(lock, LOCK["own"], lambda _n, _v, _h: [])
    with pytest.raises(SystemExit, match=".data"):
        wheel_records.record_digest("beta-2.0.data/purelib/beta.py,sha256=aa,0\n")
