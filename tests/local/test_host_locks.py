import ast
import hashlib
import importlib
import importlib.metadata
import json
import sys
from pathlib import Path
from typing import Any

import host_locks
import pytest
import umf_access
from batten.hosting.databricks import _declared, _deployment, _lock

LOCK: dict[str, Any] = {
    "profile": "fixture",
    "decision": "ADR-900",
    "targets": {
        "linux-x86_64-py3.11": "x86_64-manylinux_2_28",
        "darwin-arm64-py3.11": "aarch64-apple-darwin",
    },
    "own": ["novirhyza-batten", "novirhyza-batten-local"],
    "distributions": [
        {
            "name": "alpha",
            "version": "1.0",
            "targets": ["linux-x86_64-py3.11", "darwin-arm64-py3.11"],
            "hashes": ["sha256:aa"],
            "records": [],
        },
        {
            "name": "beta",
            "version": "2.0",
            "targets": ["linux-x86_64-py3.11"],
            "hashes": ["sha256:bb", "sha256:cc"],
            "records": [],
        },
    ],
}
LINUX = "linux-x86_64-py3.11"
OWN = {"novirhyza-batten": "0.2.0", "novirhyza-batten-local": "0.2.0"}


def test_an_install_of_exactly_the_lock_has_no_differences() -> None:
    found = _lock.Installed(LINUX, {"alpha": "1.0", "beta": "2.0", **OWN})
    assert _lock.differences(LOCK, found) == []
    assert _lock.differences(LOCK, _lock.exact(LOCK)) == []


def test_an_extra_missing_or_moved_distribution_is_a_difference() -> None:
    found = _lock.Installed(LINUX, {"alpha": "1.1", "pip": "25.0", **OWN})
    assert _lock.differences(LOCK, found) == [
        "alpha 1.1 (locked 1.0)",
        "beta absent (locked 2.0)",
        "pip 25.0 (locked absent)",
    ]


def test_the_own_distributions_share_the_host_version() -> None:
    found = _lock.Installed(
        LINUX, {"alpha": "1.0", "beta": "2.0", **OWN, "novirhyza-batten": "0.1.0"}
    )
    assert _lock.differences(LOCK, found) == ["novirhyza-batten 0.1.0 (locked 0.2.0)"]


def test_a_platform_the_lock_was_not_resolved_for_is_refused() -> None:
    found = _lock.Installed("linux-aarch64-py3.11", {"alpha": "1.0", **OWN})
    assert _lock.differences(LOCK, found) == [
        "linux-aarch64-py3.11 is not a locked target"
    ]


def test_names_are_compared_in_canonical_form() -> None:
    assert _lock.canonical("Typing_Extensions") == "typing-extensions"
    assert _lock.canonical("zope.interface") == "zope-interface"


def test_the_host_refuses_a_descriptor_that_pins_another_lock() -> None:
    with pytest.raises(ValueError, match="unsupported Databricks host profile"):
        _deployment.check_cohort({
            "id": "batten.lock/databricks-apps",
            "sha256": "0" * 64,
        })


def test_the_host_refuses_an_installed_set_that_is_not_the_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install = tmp_path / "requirements.txt"
    install.write_text("fabricated\n")
    pinned = _declared.Install(install, hashlib.sha256(b"fabricated\n").hexdigest())
    exact = _deployment.locked()
    extra = _lock.Installed(
        exact.target, {**exact.distributions, "mini-racer": "0.14.1"}
    )
    monkeypatch.setattr(_deployment, "installed", lambda: extra)
    _deployment.check_cohort(_deployment.installed_cohort())
    with pytest.raises(
        ValueError,
        match=r"dependency_unapproved: .*databricks-apps lock: mini-racer 0\.14\.1 \(locked absent\)",
    ):
        _deployment.check_installed((), pinned)
    monkeypatch.setattr(_deployment, "installed", lambda: exact)
    _deployment.check_installed((), pinned)
    with pytest.raises(ValueError, match="the deployment declares no install file"):
        _deployment.check_installed(())


@pytest.mark.parametrize("profile", sorted(host_locks.PROFILES))
def test_the_committed_lock_its_install_file_and_its_decision_agree(
    profile: str,
) -> None:
    raw = _lock.read(profile)
    install = (_lock.LOCKS / f"{profile}.txt").read_text()
    assert host_locks.problems(profile, raw, json.loads(raw), install) == []


@pytest.mark.parametrize("profile", sorted(host_locks.PROFILES))
def test_no_host_lock_carries_a_javascript_runtime(profile: str) -> None:
    names = {entry["name"] for entry in _lock.load(profile)["distributions"]}
    assert not names & {"umf-truss", "mini-racer", "nodejs-bin", "pythonmonkey"}
    assert all(entry["hashes"] for entry in _lock.load(profile)["distributions"])


def imported_modules(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found - set(sys.stdlib_module_names)


def test_the_apps_lock_carries_every_distribution_that_serving_tables_imports() -> None:
    root = Path(umf_access.__file__).parent
    modules = set().union(
        *(
            imported_modules(root / name)
            for name in ("lifecycle/head.py", "unified/table_reads.py")
        )
    )
    owners = importlib.metadata.packages_distributions()
    locked = {entry["name"] for entry in _lock.load("databricks-apps")["distributions"]}
    assert {"umf_codegen", "weft"} <= modules
    missing = {
        module: owners[module]
        for module in modules
        if not {_lock.canonical(name) for name in owners[module]} <= locked
    }
    assert missing == {}


def test_hook_modules_are_marked_in_the_lock() -> None:
    marked = {
        module: entry["name"]
        for entry in _lock.load("databricks-apps")["distributions"]
        for module in entry.get("hooks", ())
    }
    assert marked == {"typing_extensions": "typing-extensions"}


def test_the_install_file_hashes_every_line_and_marks_partial_targets(
    tmp_path: Path,
) -> None:
    (tmp_path / "own.whl").write_bytes(b"wheel")
    text = host_locks.install_file(LOCK, tmp_path)
    own = hashlib.sha256(b"wheel").hexdigest()
    assert text.splitlines() == [
        "--only-binary :all:",
        "--require-hashes",
        f"./wheels/own.whl --hash=sha256:{own}",
        "alpha==1.0 \\",
        "    --hash=sha256:aa",
        "beta==2.0 ; (sys_platform == 'linux' and platform_machine == 'x86_64') \\",
        "    --hash=sha256:bb \\",
        "    --hash=sha256:cc",
    ]


def test_a_lock_change_needs_a_decision_naming_its_digest(tmp_path: Path) -> None:
    raw = host_locks.encode(LOCK)
    record = tmp_path / "ADR-900-fixture.md"
    record.write_text("| `fixture` | `sha256:" + "0" * 64 + "` |\n")
    install = host_locks.install_file(LOCK)
    assert host_locks.problems("fixture", raw, LOCK, install, tmp_path) == [
        "fixture: no decision record ADR-900 approves sha256 of fixture.json"
    ]
    record.write_text(f"| `fixture` | `sha256:{hashlib.sha256(raw).hexdigest()}` |\n")
    assert host_locks.problems("fixture", raw, LOCK, install, tmp_path) == []


def test_metadata_that_resolves_differently_or_a_stale_install_file_fails(
    tmp_path: Path,
) -> None:
    raw = host_locks.encode(LOCK)
    (tmp_path / "ADR-900-fixture.md").write_text(
        f"`fixture` sha256:{hashlib.sha256(raw).hexdigest()}\n"
    )
    moved = {**LOCK, "distributions": LOCK["distributions"][:1]}
    assert host_locks.problems("fixture", raw, moved, "stale\n", tmp_path) == [
        "fixture: the lock differs from the packages' metadata; run `python scripts/host_locks.py write`",
        "fixture: fixture.txt is not the install file of fixture.json",
    ]


def test_compiled_requirements_parse_into_names_versions_and_hashes() -> None:
    text = (
        "-e /repo/packages/batten-storage\n"
        "Typing_Extensions==4.16.0 \\\n"
        "    --hash=sha256:aa \\\n"
        "    --hash=sha256:bb\n"
        "/repo/packages/batten-local\n"
        "psycopg[binary]==3.3.7 \\\n"
        "    --hash=sha256:cc\n"
    )
    assert host_locks.parse_compiled(text) == {
        "typing-extensions": {
            "name": "typing-extensions",
            "version": "4.16.0",
            "hashes": ["sha256:aa", "sha256:bb"],
        },
        "psycopg": {"name": "psycopg", "version": "3.3.7", "hashes": ["sha256:cc"]},
    }


def test_merge_keeps_one_entry_per_version_with_its_targets() -> None:
    profile = host_locks.Profile((), (), {"a-py3.11": "x", "b-py3.11": "y"})
    compiled = {
        "a-py3.11": "one==1 \\\n    --hash=sha256:aa\n",
        "b-py3.11": "one==1 \\\n    --hash=sha256:ab\n",
    }
    lock = host_locks.merge("fixture", profile, compiled)
    assert lock["distributions"] == [
        {
            "name": "one",
            "version": "1",
            "targets": ["a-py3.11", "b-py3.11"],
            "hashes": ["sha256:aa", "sha256:ab"],
        }
    ]


def test_only_hashes_of_wheels_that_install_on_the_target_are_kept() -> None:
    wheels = {
        ("one", "1"): {
            "sha256:linux": "one-1-cp311-cp311-manylinux_2_17_x86_64.whl",
            "sha256:newer": "one-1-cp311-cp311-manylinux_2_39_x86_64.whl",
            "sha256:mac": "one-1-cp311-cp311-macosx_11_0_arm64.whl",
            "sha256:pure": "one-1-py3-none-any.whl",
        }
    }
    item = {
        "name": "one",
        "version": "1",
        "hashes": [*wheels["one", "1"], "sha256:windows"],
    }
    assert host_locks.installable(item, LINUX, wheels) == [
        "sha256:linux",
        "sha256:pure",
    ]
    assert host_locks.installable(item, "darwin-arm64-py3.11", wheels) == [
        "sha256:mac",
        "sha256:pure",
    ]
    other = {"name": "two", "version": "1", "hashes": ["sha256:a", "sha256:b"]}
    assert host_locks.installable(other, LINUX, wheels) == ["sha256:a", "sha256:b"]


def test_a_seeded_apps_environment_passes_and_an_unlocked_installer_does_not() -> None:
    lock = _lock.load("databricks-apps")
    exact = _deployment.locked()
    bare = {
        k: v for k, v in exact.distributions.items() if k not in {"pip", "setuptools"}
    }
    seeded = {**bare, "pip": "24.0", "setuptools": "79.0.1"}
    assert _lock.differences(lock, _lock.Installed(exact.target, bare)) == []
    assert _lock.differences(lock, _lock.Installed(exact.target, seeded)) == []
    moved = {**seeded, "pip": "25.1"}
    assert _lock.differences(lock, _lock.Installed(exact.target, moved)) == [
        "pip 25.1 (locked 24.0)"
    ]


def test_a_distribution_installed_from_an_undeclared_file_is_refused() -> None:
    have = {"alpha": "1.0", "beta": "2.0", **OWN}
    assert _lock.differences(LOCK, _lock.Installed(LINUX, have)) == []
    built = _lock.Installed(LINUX, have, frozenset({"alpha", "novirhyza-batten"}))
    assert _lock.differences(LOCK, built) == [
        "alpha installed from a file that is not declared",
        "novirhyza-batten installed from a file that is not declared",
    ]


@pytest.mark.parametrize("profile", sorted(host_locks.PROFILES))
def test_the_installer_is_locked_as_tooling_that_hooks_may_not_import(
    profile: str,
) -> None:
    entries = _lock.load(profile)["distributions"]
    tooling = {e["name"]: e["version"] for e in entries if e.get("tooling")}
    assert tooling == host_locks.TOOLING
    assert not any(e.get("hooks") for e in entries if e.get("tooling"))


def site(root: Path, name: str, version: str = "1.0") -> Path:
    root.mkdir(exist_ok=True)
    (root / name).mkdir()
    (root / name / "__init__.py").write_text("")
    info = root / f"{name}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    )
    (info / "RECORD").write_text(f"{name}/__init__.py,,\n{info.name}/METADATA,,\n")
    return root


def test_a_module_that_shadows_a_locked_distribution_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = site(tmp_path / "site", "shadowme")
    dist = next(iter(importlib.metadata.distributions(path=[str(real)])))
    early = tmp_path / "early"
    early.mkdir()
    (early / "shadowme.py").write_text("")
    monkeypatch.syspath_prepend(str(real))
    importlib.invalidate_caches()
    assert _lock.shadowed("shadowme", dist) == []
    monkeypatch.syspath_prepend(str(early))
    importlib.invalidate_caches()
    [found] = _lock.shadowed("shadowme", dist)
    assert found.startswith("shadowme of shadowme resolves outside ")


def test_a_package_that_shadows_a_locked_distribution_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = site(tmp_path / "site", "shadowpkg")
    dist = next(iter(importlib.metadata.distributions(path=[str(real)])))
    site(tmp_path / "cwd", "shadowpkg")
    monkeypatch.syspath_prepend(str(real))
    monkeypatch.syspath_prepend(str(tmp_path / "cwd"))
    importlib.invalidate_caches()
    assert len(_lock.shadowed("shadowpkg", dist)) == 1


def test_two_versions_of_one_distribution_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = site(tmp_path / "one", "twice", "1.0")
    two = site(tmp_path / "two", "twice", "2.0")
    monkeypatch.setattr(sys, "path", [str(one), str(two)])
    found = _lock.installed()
    assert "twice is installed twice (1.0, 2.0)" in found.problems
    assert "twice is installed twice (1.0, 2.0)" in _lock.differences(
        LOCK,
        _lock.Installed(
            LINUX, {"alpha": "1.0", "beta": "2.0", **OWN}, problems=found.problems
        ),
    )


def test_a_host_not_started_with_safe_path_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_lock, "safe_path", lambda: False)
    [found] = _lock.installed().problems[:1]
    assert "python -P" in found


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    stdlib = tmp_path / "stdlib"
    stdlib.mkdir()
    home = site(tmp_path / "site", "ownedpkg")
    monkeypatch.setattr(_lock, "site_dirs", lambda: [home.resolve()])
    monkeypatch.setattr(
        _lock, "allowed_paths", lambda: {stdlib.resolve(), home.resolve()}
    )
    monkeypatch.setattr(_lock, "safe_path", lambda: True)
    monkeypatch.setattr(sys, "path", [str(stdlib), str(home)])
    monkeypatch.delitem(sys.modules, "sitecustomize", raising=False)
    monkeypatch.delitem(sys.modules, "usercustomize", raising=False)
    importlib.invalidate_caches()
    return stdlib, home


def only(found: _lock.Installed) -> list[str]:
    return [p for p in found.problems if "ownedpkg-" not in p]


def test_the_expected_environment_has_no_problems(env: tuple[Path, Path]) -> None:
    assert only(_lock.installed()) == []


@pytest.mark.parametrize("name", ["colorsys", "simplejson", "sitecustomize"])
def test_a_path_entry_beyond_the_stdlib_and_site_packages_is_refused(
    env: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    extra = tmp_path / "pythonpath"
    extra.mkdir()
    (extra / f"{name}.py").write_text("")
    monkeypatch.setattr(sys, "path", [str(extra), *sys.path])
    assert only(_lock.installed()) == [
        f"sys.path entry {extra} is not the standard library or the environment's site-packages"
    ]


def test_the_working_directory_on_the_path_is_refused(
    env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "path", ["", *sys.path])
    [found] = only(_lock.installed())
    assert found.startswith("sys.path entry (empty) is not")


def test_a_sitecustomize_symlinked_from_inside_an_allowed_path_passes(
    env: tuple[Path, Path], tmp_path: Path
) -> None:
    stdlib, _ = env
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "sitecustomize.py").write_text("")
    (stdlib / "sitecustomize.py").symlink_to(etc / "sitecustomize.py")
    assert only(_lock.installed()) == []


def test_a_sitecustomize_outside_the_allowed_paths_is_refused_as_a_path_entry(
    env: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "sitecustomize.py").write_text("")
    monkeypatch.setattr(sys, "path", [str(elsewhere), *sys.path])
    assert len(only(_lock.installed())) == 1


@pytest.mark.parametrize(
    "name", ["planted.pth", "sitecustomize.py", "stray.py", "stray"]
)
def test_a_file_in_site_packages_that_no_distribution_lists_is_refused(
    env: tuple[Path, Path], name: str
) -> None:
    _, home = env
    (home / name).mkdir() if name == "stray" else (home / name).write_text("")
    (home / "__pycache__").mkdir()
    assert only(_lock.installed()) == [
        f"{name} in {home.resolve()} belongs to no installed distribution"
    ]


def test_a_distribution_without_a_record_is_refused(env: tuple[Path, Path]) -> None:
    _, home = env
    (home / "ownedpkg-1.0.dist-info" / "RECORD").unlink()
    dist = next(iter(importlib.metadata.distributions(path=[str(home)])))
    assert _lock.shadowed("ownedpkg", dist) == [
        "ownedpkg has no RECORD, so its modules cannot be checked"
    ]


def test_a_module_that_cannot_be_located_is_refused(
    env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(name: str) -> None:
        raise ValueError("no spec")

    monkeypatch.setattr(_lock, "find_spec", broken)
    dist = next(iter(importlib.metadata.distributions(path=[str(env[1])])))
    assert _lock.shadowed("ownedpkg", dist) == [
        "ownedpkg of ownedpkg cannot be located: no spec"
    ]


@pytest.mark.parametrize(
    "path",
    [
        "examples/time-tracker/databricks/app.yaml",
        "examples/time-tracker/databricks/databricks.yml",
        "scripts/workspace_host_build.py",
    ],
)
def test_the_host_start_commands_use_safe_path(path: str) -> None:
    text = (Path(__file__).resolve().parents[2] / path).read_text()
    assert any(
        marker in text
        for marker in ("  - python\n  - -P\n", "[python, -P,", '["python", "-P",')
    )
    assert "[python, run" not in text and '["python", "app.py' not in text


def test_installed_records_the_archive_hash_of_a_direct_install(
    env: tuple[Path, Path],
) -> None:
    _, home = env
    info = home / "ownedpkg-1.0.dist-info"
    (info / "direct_url.json").write_text(
        '{"url": "file:///w.whl", "archive_info": {"hashes": {"sha256": "ef"}}}'
    )
    with (info / "RECORD").open("a") as record:
        record.write(f"{info.name}/direct_url.json,,\n")
    found = _lock.installed()
    assert found.direct == {"ownedpkg"}
    assert found.archives == {"ownedpkg": "ef"}
    assert found.layouts["ownedpkg"] == (
        "ownedpkg-1.0.dist-info/METADATA",
        "ownedpkg-1.0.dist-info/direct_url.json",
        "ownedpkg/__init__.py",
    )
    assert found.owners["ownedpkg"] == {"ownedpkg"}
