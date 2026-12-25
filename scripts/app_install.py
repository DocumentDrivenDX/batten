"""The App's install file and the wheels it installs from files, as the preparation
declares them in `application.umf.json` (ADR-024)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from batten.hosting.databricks import _lock
from host_locks import install_file
from packaging.utils import canonicalize_name, parse_wheel_filename
from wheel_records import published_wheels

PROFILE = "databricks-apps"
OPERATOR = "databricks-operator"


def declare_wheels(directory: Path) -> list[dict[str, str]]:
    declared = []
    for path in sorted(directory.glob("*.whl")):
        name, version, _, _ = parse_wheel_filename(path.name)
        declared.append({
            "name": canonicalize_name(name),
            "version": str(version),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    return declared


def declare_install(
    source: Path, wheels: Path | None, folder: Path, profile: str = PROFILE
) -> dict[str, Any]:
    """Writes the App's `requirements.txt` into `source` and declares it, and the wheels.
    Without wheels, Batten's own distributions are pinned from PyPI at this version."""
    lock = _lock.load(profile)
    target = source / "requirements.txt"
    if wheels is None:
        published = published_wheels(lock["own"])
        target.write_text(install_file(lock, None, published))
        declared: dict[str, Any] = {}
    else:
        if wheels.resolve() != (source / "wheels").resolve():
            raise ValueError(f"the wheels must be in {source / 'wheels'}")
        target.write_text(install_file(lock, wheels))
        declared = {"wheels": declare_wheels(wheels)}
    return {
        **declared,
        "install": {
            "path": Path(os.path.relpath(target, folder)).as_posix(),
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        },
    }


def write_operator_install(target: Path, wheels: Path | None) -> None:
    """Writes the operator's install file (ADR-025): Batten's own wheels from `wheels`, or
    from PyPI at this version, and the operator's lock. It is not declared: the App never
    installs it, and the operator's commands do not check how their environment was built."""
    lock = _lock.load(OPERATOR)
    if wheels is None:
        target.write_text(install_file(lock, None, published_wheels(lock["own"])))
    else:
        target.write_text(install_file(lock, wheels))
