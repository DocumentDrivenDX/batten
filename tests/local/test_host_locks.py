import hashlib
import importlib
import importlib.metadata
import json
import sys
from pathlib import Path
from typing import Any

import host_locks
import pytest
from batten.hosting.databricks import _deployment, _lock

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
        },
        {
            "name": "beta",
            "version": "2.0",
            "targets": ["linux-x86_64-py3.11"],
            "hashes": ["sha256:bb", "sha256:cc"],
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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exact = _deployment.locked()
    extra = _lock.Installed(
        exact.target, {**exact.distributions, "mini-racer": "0.14.1"}
    )
    monkeypatch.setattr(_deployment, "installed", lambda: extra)
    with pytest.raises(
        ValueError,
        match=r"dependency_unapproved: .*databricks-apps lock: mini-racer 0\.14\.1 \(locked absent\)",
    ):
        _deployment.check_cohort(_deployment.installed_cohort())
    monkeypatch.setattr(_deployment, "installed", lambda: exact)
    _deployment.check_cohort(_deployment.installed_cohort())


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


def test_a_third_party_distribution_from_a_direct_url_is_refused() -> None:
    have = {"alpha": "1.0", "beta": "2.0", **OWN}
    own = _lock.Installed(LINUX, have, frozenset(OWN))
    assert _lock.differences(LOCK, own) == []
    built = _lock.Installed(LINUX, have, frozenset({"alpha", *OWN}))
    assert _lock.differences(LOCK, built) == ["alpha installed from a direct URL"]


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
    dist = next(importlib.metadata.distributions(path=[str(real)]))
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
    dist = next(importlib.metadata.distributions(path=[str(real)]))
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


@pytest.mark.parametrize("path", ["examples/time-tracker/databricks/app.yaml"])
def test_the_host_start_commands_use_safe_path(path: str) -> None:
    text = (Path(__file__).resolve().parents[2] / path).read_text()
    assert "  - python\n  - -P\n" in text
