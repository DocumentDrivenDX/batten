import host_locks
import pytest
from batten.hosting.databricks import _lock

LINUX = "linux-x86_64-py3.11"
ARM = "linux-aarch64-py3.11"


def test_a_distribution_without_a_wheel_for_a_target_stops_the_lock() -> None:
    wheels = {
        ("one", "1"): {"sha256:x86": "one-1-cp311-cp311-manylinux_2_17_x86_64.whl"}
    }
    profile = host_locks.Profile(
        (), (), {LINUX: "x86_64", ARM: "aarch64"}, application=False
    )
    compiled = dict.fromkeys(profile.targets, "one==1 \\\n    --hash=sha256:x86\n")
    with pytest.raises(ValueError, match=f"publishes no wheel for {ARM}"):
        host_locks.merge("fixture", profile, compiled, wheels)


def test_a_pure_wheel_is_kept_on_both_linux_machine_types() -> None:
    wheels = {
        ("one", "1"): {
            "sha256:x86": "one-1-cp311-cp311-manylinux_2_17_x86_64.whl",
            "sha256:arm": "one-1-cp311-cp311-manylinux_2_17_aarch64.manylinux2014_aarch64.whl",
            "sha256:pure": "one-1-py3-none-any.whl",
        }
    }
    item = {"name": "one", "version": "1", "hashes": list(wheels["one", "1"])}
    assert host_locks.installable(item, LINUX, wheels) == ["sha256:x86", "sha256:pure"]
    assert host_locks.installable(item, ARM, wheels) == ["sha256:arm", "sha256:pure"]


@pytest.mark.parametrize("profile", ["databricks-apps", "databricks-operator"])
def test_every_workspace_lock_installs_on_both_linux_machine_types(
    profile: str,
) -> None:
    lock = _lock.load(profile)
    assert {LINUX, ARM} <= set(lock["targets"])
    assert [e["name"] for e in lock["distributions"] if ARM not in e["targets"]] == []
    assert [e["name"] for e in lock["distributions"] if LINUX not in e["targets"]] == []


def test_a_linux_aarch64_install_of_the_apps_lock_has_no_differences() -> None:
    lock = _lock.load("databricks-apps")
    own = dict.fromkeys(lock["own"], "0.1.0")
    found = _lock.Installed(ARM, {**(_lock.expected(lock, ARM) or {}), **own})
    assert _lock.differences(lock, found) == []
