from __future__ import annotations

import json
import platform
import re
import sys
from dataclasses import dataclass
from importlib.metadata import distributions
from pathlib import Path
from typing import Any

LOCKS = Path(__file__).resolve().parent.parent / "locks"


@dataclass(frozen=True)
class Installed:
    target: str
    distributions: dict[str, str]


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def target() -> str:
    python = f"{sys.version_info[0]}.{sys.version_info[1]}"
    return f"{sys.platform}-{platform.machine().lower()}-py{python}"


def read(profile: str) -> bytes:
    return (LOCKS / f"{profile}.json").read_bytes()


def installed() -> Installed:
    found: dict[str, str] = {}
    for dist in distributions():
        name = dist.metadata["Name"]
        if name:
            found[canonical(name)] = dist.version
    return Installed(target(), found)


def expected(lock: dict[str, Any], where: str) -> dict[str, str] | None:
    if where not in lock["targets"]:
        return None
    return {
        entry["name"]: entry["version"]
        for entry in lock["distributions"]
        if where in entry["targets"]
    }


def exact(lock: dict[str, Any], version: str = "0.1.0") -> Installed:
    where = next(iter(lock["targets"]))
    locked = expected(lock, where) or {}
    return Installed(where, {**locked, **dict.fromkeys(lock["own"], version)})


def differences(lock: dict[str, Any], found: Installed) -> list[str]:
    want = expected(lock, found.target)
    if want is None:
        return [f"{found.target} is not a locked target"]
    have = found.distributions
    own = have.get("novirhyza-batten-local", "the host's version")
    want = {**want, **dict.fromkeys(lock["own"], own)}
    return [
        f"{name} {have.get(name, 'absent')} (locked {want.get(name, 'absent')})"
        for name in sorted(want.keys() | have.keys())
        if want.get(name) != have.get(name)
    ]


def load(profile: str) -> dict[str, Any]:
    return json.loads(read(profile))
