import hashlib
import importlib
import json
import sys
from pathlib import Path

import pytest
import wheel_tops
from batten.hosting.databricks import _deployment, _lock
from prepare_databricks_app import prepare
from test_databricks_jobs_deployment import build, identities
from test_host_locks import LINUX, LOCK

APP = _lock.Wheel("example-app", "1.0", "a" * 64)
BATTEN = _lock.Wheel("novirhyza-batten", "0.2.0", "b" * 64)
LOCAL = _lock.Wheel("novirhyza-batten-local", "0.2.0", "c" * 64)
DECLARED = (BATTEN, LOCAL, APP)


class Site:
    def __init__(self, root: Path) -> None:
        self.home = root / "site-packages"
        self.scripts = root / "bin"
        self.home.mkdir()
        self.scripts.mkdir()

    def add(
        self, name: str, version: str, files: dict[str, str], sha256: str | None = None
    ) -> None:
        info = f"{name.replace('-', '_')}-{version}.dist-info"
        listed = {
            **files,
            f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        }
        if sha256 is not None:
            url = {
                "url": "file:///w.whl",
                "archive_info": {"hashes": {"sha256": sha256}},
            }
            listed[f"{info}/direct_url.json"] = json.dumps(url)
        for path, text in listed.items():
            target = (self.home / path).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        record = [f"{path},," for path in [*listed, f"{info}/RECORD"]]
        (self.home / info / "RECORD").write_text("\n".join(record) + "\n")


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Site:
    place = Site(tmp_path)
    home = place.home.resolve()
    monkeypatch.setattr(_lock, "site_dirs", lambda: [home])
    monkeypatch.setattr(_lock, "allowed_paths", lambda: {home})
    monkeypatch.setattr(_lock, "scripts_dir", lambda: place.scripts.resolve())
    monkeypatch.setattr(_lock, "safe_path", lambda: True)
    monkeypatch.setattr(_lock, "target", lambda: LINUX)
    monkeypatch.setattr(sys, "path", [str(home)])
    importlib.invalidate_caches()
    place.add("alpha", "1.0", {"alpha/__init__.py": "", "alpha/core.py": ""})
    place.add("beta", "2.0", {"beta.py": ""})
    place.add("novirhyza-batten", "0.2.0", {"batten/runtime.py": ""}, "b" * 64)
    place.add(
        "novirhyza-batten-local",
        "0.2.0",
        {"batten/hosting.py": "", "../bin/batten": ""},
        "c" * 64,
    )
    return place


def application(site: Site, extra: dict[str, str] | None = None) -> None:
    files = {"example_app/__init__.py": "", **(extra or {})}
    site.add("example-app", "1.0", files, "a" * 64)


def refused(wheels: tuple[_lock.Wheel, ...] = DECLARED) -> list[str]:
    return _lock.differences(LOCK, _lock.installed(), wheels)


def test_the_declared_wheels_are_admitted_beside_the_lock(site: Site) -> None:
    application(site)
    assert refused() == []


def test_an_application_wheel_without_a_declaration_is_refused(site: Site) -> None:
    application(site)
    assert refused((BATTEN, LOCAL)) == [
        "example-app 1.0 (locked absent)",
        "example-app installed from a file that is not declared",
    ]


def test_a_wheel_with_another_hash_or_version_is_refused(site: Site) -> None:
    application(site)
    other = _lock.Wheel("example-app", "1.0", "d" * 64)
    moved = _lock.Wheel("novirhyza-batten", "0.1.0", "b" * 64)
    assert refused((BATTEN, LOCAL, other)) == [
        "example-app was not installed from the declared wheel"
    ]
    assert refused((moved, LOCAL, APP)) == [
        "novirhyza-batten was not installed from the declared wheel"
    ]


def test_a_vendored_top_level_module_in_the_application_wheel_is_refused(
    site: Site,
) -> None:
    application(site, {"six.py": ""})
    assert refused() == [
        "example-app installs six.py outside its own names (example_app)"
    ]


def test_a_path_file_in_the_application_wheel_is_refused(site: Site) -> None:
    application(site, {"evil.pth": "import os"})
    assert "example-app installs the path file evil.pth" in refused()


def test_an_application_wheel_that_overwrites_a_locked_file_is_refused(
    site: Site,
) -> None:
    application(site, {"alpha/core.py": "replaced"})
    assert refused() == [
        "example-app installs alpha outside its own names (example_app)"
    ]


def test_an_application_wheel_that_installs_outside_site_packages_is_refused(
    site: Site,
) -> None:
    application(site, {"../bin/tool": ""})
    assert refused() == ["example-app installs tool outside site-packages"]


def test_a_batten_wheel_that_carries_another_package_is_refused(site: Site) -> None:
    site.add(
        "novirhyza-batten-storage",
        "0.2.0",
        {"batten/storage.py": "", "requests/__init__.py": "", "boot.pth": ""},
        "e" * 64,
    )
    storage = _lock.Wheel("novirhyza-batten-storage", "0.2.0", "e" * 64)
    lock = {**LOCK, "own": [*LOCK["own"], "novirhyza-batten-storage"]}
    application(site)
    assert _lock.differences(lock, _lock.installed(), (*DECLARED, storage)) == [
        "novirhyza-batten-storage installs requests outside its own names (batten)",
        "novirhyza-batten-storage installs the path file boot.pth",
    ]


def test_the_application_package_may_not_be_shared(site: Site) -> None:
    site.add("gamma", "1.0", {"example_app/patch.py": ""})
    application(site)
    lock = {
        **LOCK,
        "distributions": [
            *LOCK["distributions"],
            {
                "name": "gamma",
                "version": "1.0",
                "targets": [LINUX],
                "hashes": [],
                "top": ["example_app"],
            },
        ],
    }
    assert _lock.differences(lock, _lock.installed(), DECLARED) == [
        "example_app of example-app also belongs to gamma"
    ]


def test_a_locked_distribution_from_an_index_with_foreign_content_is_refused(
    site: Site,
) -> None:
    site.add("alpha", "1.0", {"alpha/__init__.py": "", "six.py": ""})
    application(site)
    found = _lock.installed()
    assert "alpha" not in found.direct
    assert _lock.differences(LOCK, found, DECLARED) == [
        "alpha installs six.py outside its own names (alpha)"
    ]


def test_a_locked_path_file_is_admitted_only_when_its_wheel_has_it(site: Site) -> None:
    site.add("beta", "2.0", {"beta.py": "", "beta.pth": ""})
    application(site)
    lock = {
        **LOCK,
        "distributions": [
            LOCK["distributions"][0],
            {**LOCK["distributions"][1], "top": ["beta.pth", "beta.py"]},
        ],
    }
    assert _lock.differences(lock, _lock.installed(), DECLARED) == []
    assert _lock.differences(LOCK, _lock.installed(), DECLARED) == [
        "beta installs the path file beta.pth"
    ]


def test_an_application_named_like_a_startup_module_is_refused(site: Site) -> None:
    named = _lock.Wheel("sitecustomize", "1.0", "f" * 64)
    assert refused((BATTEN, LOCAL, named)) == [
        "the application wheel sitecustomize is a module the interpreter runs at start"
    ]


def test_two_application_wheels_or_a_locked_name_are_refused(site: Site) -> None:
    second = _lock.Wheel("other-app", "1.0", "f" * 64)
    named = _lock.Wheel("alpha", "1.0", "f" * 64)
    assert refused((*DECLARED, second)) == [
        "more than one application wheel is declared"
    ]
    assert refused((BATTEN, LOCAL, named)) == [
        "the application wheel alpha is a locked distribution"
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
        _lock.declared_wheels(value)


def test_the_preparation_declares_the_wheels_and_only_the_host_start_checks_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "prepare_databricks_app.compile_install_statements",
        lambda _command: ["SELECT 1"],
    )
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    (wheels / "example_app-1.0-py3-none-any.whl").write_bytes(b"fabricated wheel")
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
        wheels=wheels,
    )
    deployment = _deployment.load(directory, archive, approval)
    declared = _lock.Wheel(
        "example-app", "1.0", hashlib.sha256(b"fabricated wheel").hexdigest()
    )
    assert deployment.wheels == (declared,)
    with pytest.raises(ValueError, match="dependency_unapproved: .*umf-codegen"):
        _deployment.check_installed(deployment.wheels)
    running = _lock.Installed(
        exact.target,
        {**exact.distributions, "example-app": "1.0"},
        frozenset({"example-app"}),
        archives={"example-app": declared.sha256},
    )
    monkeypatch.setattr(_deployment, "installed", lambda: running)
    _deployment.check_installed(deployment.wheels)
    with pytest.raises(ValueError, match="dependency_unapproved: .*example-app"):
        _deployment.check_installed(())


def test_the_lock_pins_the_top_level_names_of_each_locked_wheel() -> None:
    wheels = {
        "alpha": [
            ["alpha/__init__.py", "alpha-1.0.dist-info/RECORD"],
            ["alpha/__init__.py", "_alpha.abi3.so", "alpha-1.0.dist-info/RECORD"],
        ],
        "beta": [["beta-2.0.data/purelib/beta.py", "beta-2.0.data/scripts/beta"]],
    }
    lock = json.loads(json.dumps(LOCK))
    wheel_tops.annotate(lock, LOCK["own"], lambda name, _v, _h: wheels[name])
    assert [entry["top"] for entry in lock["distributions"]] == [
        ["_alpha.abi3.so", "alpha"],
        ["<scripts>", "beta.py"],
    ]
    with pytest.raises(SystemExit, match="no locked wheel of alpha 1.0"):
        wheel_tops.annotate(lock, LOCK["own"], lambda _n, _v, _h: [])
