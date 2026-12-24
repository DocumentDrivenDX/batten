import base64
import copy
import hashlib
import importlib
import json
import sys
from pathlib import Path
from typing import Any

import host_locks
import pytest
import wheel_records
from batten.hosting.databricks import _declared, _deployment, _lock
from prepare_databricks_app import prepare
from test_databricks_jobs_deployment import build, identities
from test_host_locks import LINUX, LOCK

APP = _declared.Wheel("example-app", "1.0", "a" * 64)
BATTEN = _declared.Wheel("novirhyza-batten", "0.2.0", "b" * 64)
LOCAL = _declared.Wheel("novirhyza-batten-local", "0.2.0", "c" * 64)
DECLARED = (BATTEN, LOCAL, APP)
SCRIPTS = "[console_scripts]\nbatten = batten.hosting:main\n"
NAMESPACE = {"nsa": {"ns/a.py": "A = 1\n"}, "nsb": {"ns/b.py": "B = 1\n"}}


class Site:
    def __init__(self, root: Path) -> None:
        self.home = root / "site-packages"
        self.scripts = root / "bin"
        self.home.mkdir()
        self.scripts.mkdir()
        self.lock: dict[str, Any] = copy.deepcopy(LOCK)

    def add(
        self,
        name: str,
        version: str,
        files: dict[str, str],
        sha256: str | None = None,
        record: dict[str, str] | None = None,
    ) -> str:
        """Writes the files and an installed RECORD, whose hashes are those of `record`
        where given, and returns that RECORD."""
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
        lines = []
        for path, text in listed.items():
            target = (self.home / path).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
            claimed = (record or {}).get(path, text)
            digest = hashlib.sha256(claimed.encode()).digest()
            encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            lines.append(f"{path},sha256={encoded},{len(claimed)}")
        lines.append(f"{info}/RECORD,,")
        text = "\n".join(lines) + "\n"
        (self.home / info / "RECORD").write_text(text)
        return text

    def locked(self, name: str, version: str, files: dict[str, str]) -> None:
        record = self.add(name, version, files)
        entry = {
            "name": name,
            "version": version,
            "targets": [LINUX],
            "hashes": [],
            "records": [wheel_records.record_digest(record)],
        }
        self.lock["distributions"] = [
            *(e for e in self.lock["distributions"] if e["name"] != name),
            entry,
        ]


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
    place.locked("alpha", "1.0", {"alpha/__init__.py": "", "alpha/core.py": "X = 1\n"})
    place.locked("beta", "2.0", {"beta.py": ""})
    place.add("novirhyza-batten", "0.2.0", {"batten/runtime.py": ""}, "b" * 64)
    place.add(
        "novirhyza-batten-local",
        "0.2.0",
        {
            "batten/hosting.py": "",
            "../bin/batten": "",
            "novirhyza_batten_local-0.2.0.dist-info/entry_points.txt": SCRIPTS,
        },
        "c" * 64,
    )
    return place


def application(site: Site, extra: dict[str, str] | None = None) -> None:
    files = {"example_app/__init__.py": "", **(extra or {})}
    site.add("example-app", "1.0", files, "a" * 64)


def refused(site: Site, wheels: tuple[_declared.Wheel, ...] = DECLARED) -> list[str]:
    return _lock.differences(site.lock, _lock.installed(), wheels)


def test_the_declared_wheels_are_admitted_beside_the_lock(site: Site) -> None:
    application(site)
    assert refused(site) == []


def test_an_application_wheel_without_a_declaration_is_refused(site: Site) -> None:
    application(site)
    assert refused(site, (BATTEN, LOCAL)) == [
        "example-app 1.0 (locked absent)",
        "example-app installed from a file that is not declared",
    ]


def test_a_wheel_with_another_hash_or_version_is_refused(site: Site) -> None:
    application(site)
    other = _declared.Wheel("example-app", "1.0", "d" * 64)
    moved = _declared.Wheel("novirhyza-batten", "0.1.0", "b" * 64)
    assert refused(site, (BATTEN, LOCAL, other)) == [
        "example-app was not installed from the declared wheel"
    ]
    assert refused(site, (moved, LOCAL, APP)) == [
        "novirhyza-batten was not installed from the declared wheel"
    ]


def test_a_vendored_top_level_module_in_the_application_wheel_is_refused(
    site: Site,
) -> None:
    application(site, {"six.py": ""})
    assert refused(site) == [
        "example-app installs six.py outside its own package example_app"
    ]


def test_a_path_file_in_the_application_wheel_is_refused(site: Site) -> None:
    application(site, {"evil.pth": "import os"})
    assert "example-app installs the path file evil.pth" in refused(site)


def test_an_application_wheel_that_overwrites_a_locked_file_is_refused(
    site: Site,
) -> None:
    application(site, {"alpha/core.py": "replaced"})
    found = refused(site)
    assert "example-app installs alpha outside its own package example_app" in found
    assert "alpha/core.py belongs to alpha and example-app" in found
    assert "alpha/core.py of alpha differs from its RECORD" in found


def test_an_application_wheel_that_installs_outside_site_packages_is_refused(
    site: Site,
) -> None:
    application(site, {"../bin/tool": ""})
    assert refused(site) == [
        "../bin/tool of example-app is outside site-packages and not one of its entry-point scripts"
    ]


def test_a_batten_wheel_that_carries_another_package_is_refused(site: Site) -> None:
    site.add(
        "novirhyza-batten-storage",
        "0.2.0",
        {"batten/storage.py": "", "requests/__init__.py": "", "boot.pth": ""},
        "e" * 64,
    )
    storage = _declared.Wheel("novirhyza-batten-storage", "0.2.0", "e" * 64)
    site.lock["own"] = [*site.lock["own"], "novirhyza-batten-storage"]
    application(site)
    assert refused(site, (*DECLARED, storage)) == [
        "novirhyza-batten-storage installs requests outside its own package batten",
        "novirhyza-batten-storage installs the path file boot.pth",
    ]


def test_the_application_package_may_not_be_shared(site: Site) -> None:
    site.locked("gamma", "1.0", {"example_app/patch.py": ""})
    application(site)
    assert refused(site) == ["example_app of example-app also belongs to gamma"]


@pytest.mark.parametrize(
    "files",
    [
        {"alpha/__init__.py": "", "alpha/core.py": "X = 1\n", "six.py": ""},
        {"alpha/__init__.py": "", "alpha/core.py": "X = 2\n"},
        {
            "alpha/__init__.py": "",
            "alpha/core.py": "X = 1\n",
            "alpha/_vendor/six.py": "",
        },
    ],
)
def test_a_locked_distribution_that_is_not_its_locked_wheel_is_refused(
    site: Site, files: dict[str, str]
) -> None:
    site.add("alpha", "1.0", files)
    application(site)
    found = _lock.installed()
    assert "alpha" not in found.direct
    assert _lock.differences(site.lock, found, DECLARED) == [
        "alpha differs from its locked wheel"
    ]


def test_a_record_that_lies_about_a_file_is_refused(site: Site) -> None:
    site.add(
        "alpha",
        "1.0",
        {"alpha/__init__.py": "", "alpha/core.py": "import os\n"},
        record={"alpha/core.py": "X = 1\n"},
    )
    application(site)
    assert refused(site) == ["alpha/core.py of alpha differs from its RECORD"]


def test_a_namespace_sibling_cannot_overwrite_or_add_to_another(site: Site) -> None:
    for name, files in NAMESPACE.items():
        site.locked(name, "1.0", files)
    application(site)
    assert refused(site) == []
    site.add(
        "nsa", "1.0", {"ns/a.py": "A = 1\n", "ns/b.py": "B = 2\n", "ns/six.py": ""}
    )
    assert sorted(refused(site)) == [
        "ns/b.py belongs to nsa and nsb",
        "ns/b.py of nsb differs from its RECORD",
        "nsa differs from its locked wheel",
    ]


def test_a_file_no_record_lists_is_refused(site: Site) -> None:
    application(site)
    (site.home / "alpha" / "planted.py").write_text("")
    (site.home / "alpha" / "__pycache__").mkdir()
    (site.home / "alpha" / "__pycache__" / "core.cpython-311.pyc").write_bytes(b"")
    [found] = refused(site)
    assert found.endswith("alpha/planted.py is listed in no distribution's RECORD")


def test_unlisted_bytecode_is_admitted_only_beside_its_listed_source(
    site: Site,
) -> None:
    application(site)
    cache = site.home / "alpha" / "__pycache__"
    cache.mkdir()
    (cache / "core.cpython-311.pyc").write_bytes(b"")
    (cache / "planted.cpython-311.pyc").write_bytes(b"")
    (site.home / "alpha" / "evil.pyc").write_bytes(b"")
    found = refused(site)
    assert len(found) == 2
    assert found[1].endswith(
        "alpha/__pycache__/planted.cpython-311.pyc is listed in no distribution's RECORD"
    )
    assert found[0].endswith("alpha/evil.pyc is listed in no distribution's RECORD")


def test_a_locked_wheel_may_write_outside_site_packages_only_its_entry_point_scripts(
    site: Site,
) -> None:
    site.locked(
        "gamma",
        "1.0",
        {
            "gamma/__init__.py": "",
            "gamma-1.0.dist-info/entry_points.txt": "[console_scripts]\ngamma = gamma:main\n",
            "../bin/gamma": "",
            "../bin/python3": "#!/bin/sh\n",
            "../evil_data.txt": "",
        },
    )
    application(site)
    assert refused(site) == [
        f"../{name} of gamma is outside site-packages and not one of its entry-point scripts"
        for name in ("bin/python3", "evil_data.txt")
    ]


def test_pip_may_write_its_scripts_for_the_running_interpreter(site: Site) -> None:
    current = "pip{}.{}".format(*sys.version_info[:2])
    site.locked(
        "pip",
        "24.0",
        {
            "pip/__init__.py": "",
            "pip-24.0.dist-info/entry_points.txt": "[console_scripts]\n"
            + "".join(f"{n} = pip:main\n" for n in ("pip", "pip3", "pip3.12")),
            "../bin/pip": "",
            "../bin/pip3": "",
            f"../bin/{current}": "",
        },
    )
    application(site)
    assert refused(site) == []


def test_an_entry_point_script_may_not_take_the_interpreter_name(site: Site) -> None:
    site.add(
        "novirhyza-batten-local",
        "0.2.0",
        {
            "batten/hosting.py": "",
            "../bin/python": "",
            "../bin/other": "",
            "novirhyza_batten_local-0.2.0.dist-info/entry_points.txt": SCRIPTS
            + "python = batten.hosting:main\n",
        },
        "c" * 64,
    )
    application(site)
    assert refused(site) == [
        f"../bin/{name} of novirhyza-batten-local is outside site-packages and not one of its entry-point scripts"
        for name in ("python", "other")
    ]


def test_listed_bytecode_needs_its_listed_source(site: Site) -> None:
    site.locked(
        "delta",
        "1.0",
        {"delta/__init__.py": "", "delta/__pycache__/x.cpython-311.pyc": ""},
    )
    application(site)
    assert refused(site) == [
        "delta/__pycache__/x.cpython-311.pyc of delta is bytecode without its source"
    ]


def test_an_application_named_like_a_startup_module_is_refused(site: Site) -> None:
    named = _declared.Wheel("sitecustomize", "1.0", "f" * 64)
    assert refused(site, (BATTEN, LOCAL, named)) == [
        "the application wheel sitecustomize is a module the interpreter runs at start"
    ]


def test_two_application_wheels_or_a_locked_name_are_refused(site: Site) -> None:
    second = _declared.Wheel("other-app", "1.0", "f" * 64)
    named = _declared.Wheel("alpha", "1.0", "f" * 64)
    assert refused(site, (*DECLARED, second)) == [
        "more than one application wheel is declared"
    ]
    assert refused(site, (BATTEN, LOCAL, named)) == [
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
        _declared.declared_wheels(value)


def test_the_preparation_declares_the_wheels_and_only_the_host_start_checks_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preparation writes the App's install file and pins it beside the wheels."""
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
    with pytest.raises(ValueError, match="dependency_unapproved: .*umf-codegen"):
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
