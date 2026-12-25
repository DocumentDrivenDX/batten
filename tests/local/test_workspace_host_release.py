from __future__ import annotations

import base64
import hashlib
import json
import zipfile
from pathlib import Path
from types import ModuleType

import pytest
import workspace_host_build
import workspace_host_embedded
import workspace_host_run
from batten.hosting.databricks._deployment import load
from host_locks import OWN
from workspace_host_build import Person, build_wheels, prepared_release, restamp
from workspace_host_names import HostNames

ENDPOINT = "projects/p/branches/b/endpoints/e"


def test_the_workspace_host_release_prepares_and_loads(tmp_path: Path) -> None:
    folder = tmp_path / "stage"
    (folder / "wheels").mkdir(parents=True)
    for name in OWN:
        wheel = f"{name.replace('-', '_')}-0.1.0a5-py3-none-any.whl"
        (folder / "wheels" / wheel).write_bytes(name.encode())
    person = Person("person@example.org", "1@2")
    digest = prepared_release(
        folder, person, ENDPOINT, "db.example.net", "postgres:p/ledger"
    )
    deployment = load(folder / "deployment", folder / "app.bab", digest)
    assert deployment.resource == "postgres:p/ledger"
    assert deployment.operation_names == ("read", "write")
    application = json.loads((folder / "deployment/application.umf.json").read_text())
    declared = application["extensions"]["batten.application"]
    assert {w["name"] for w in declared["wheels"]} == set(OWN)
    assert (folder / "requirements.txt").is_file()


def test_a_restamped_wheel_has_a_record_that_matches_its_files(tmp_path: Path) -> None:
    wheel = tmp_path / "novirhyza_batten-0.1.0a5-py3-none-any.whl"
    info = "novirhyza_batten-0.1.0a5.dist-info"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("batten/__init__.py", "")
        archive.writestr(
            f"{info}/METADATA", "Name: novirhyza-batten\nVersion: 0.1.0a5\n"
        )
        archive.writestr(f"{info}/RECORD", "stale")
    restamped = restamp(wheel, "0.1.0a5.post1")
    with zipfile.ZipFile(restamped) as archive:
        names = archive.namelist()
        record = "novirhyza_batten-0.1.0a5.post1.dist-info/RECORD"
        rows = [line.split(",") for line in archive.read(record).decode().splitlines()]
        assert b"Version: 0.1.0a5.post1" in archive.read(
            "novirhyza_batten-0.1.0a5.post1.dist-info/METADATA"
        )
        assert sorted(row[0] for row in rows) == sorted(names)
        for name, hashed, size in rows:
            if name == record:
                assert (hashed, size) == ("", "")
                continue
            data = archive.read(name)
            expected = base64.urlsafe_b64encode(hashlib.sha256(data).digest())
            assert hashed == "sha256=" + expected.decode().rstrip("=")
            assert int(size) == len(data)


def test_building_wheels_refuses_a_folder_that_already_holds_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def no_build(*args: object, **kwargs: object) -> None:
        pytest.fail("build_wheels started a build in a folder that holds a wheel")

    monkeypatch.setattr(workspace_host_build.subprocess, "run", no_build)
    (tmp_path / "wheels").mkdir()
    (tmp_path / "wheels" / "stale-0.1.0-py3-none-any.whl").write_bytes(b"old")
    with pytest.raises(SystemExit, match="already holds wheels"):
        build_wheels(tmp_path)
    assert [p.name for p in (tmp_path / "wheels").iterdir()] == [
        "stale-0.1.0-py3-none-any.whl"
    ]


@pytest.mark.parametrize("module", [workspace_host_run, workspace_host_embedded])
def test_a_run_that_never_finishes_ends_the_poll_with_its_id_and_a_failure(
    module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[tuple[str, ...]] = []
    polls = 0

    def fake(profile: str, *args: str, check: bool = True) -> str:
        nonlocal polls
        calls.append(args)
        if args[:2] in (("jobs", "run-now"), ("jobs", "submit")):
            return json.dumps({"run_id": 77})
        if args[:2] == ("jobs", "get-run"):
            polls += 1
            if polls > 3:
                pytest.fail("the poll kept asking after its deadline passed")
            return json.dumps({"state": {"life_cycle_state": "RUNNING"}})
        if args[:2] == ("postgres", "get-endpoint"):
            return json.dumps({"status": {"hosts": {"host": "db.example.net"}}})
        if args[:2] == ("workspace", "list"):
            return "[]"
        return ""

    monkeypatch.setattr(module, "databricks", fake)
    monkeypatch.setattr(module, "RUN_SECONDS", -1)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    if module is workspace_host_run:
        monkeypatch.setattr(module, "remote", lambda *_: "/base")
        monkeypatch.setattr(module, "app_info", lambda *_: {"client_id": "c"})
        monkeypatch.setattr(module, "workspace", lambda *_: ("p@example.org", "1", "2"))
        result = module.run_job("dev", HostNames("t"), [])
    else:
        result = module.start("dev", 1, "key")
    assert result == 1
    assert "run 77" in capsys.readouterr().err
    assert ("jobs", "cancel-run", "77") in calls
