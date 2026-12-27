from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import Any

from . import _lock
from ._declared import canonical
from ._install_file import install_file

PROFILE = "databricks-apps"
OPERATOR = "databricks-operator"
INDEX = "https://pypi.org/pypi"


def published_wheels(names: Iterable[str]) -> list[str]:
    """Batten's own wheels on PyPI at the version of the running `batten-local`."""
    version = installed_version("novirhyza-batten-local")
    lines = []
    for name in sorted(names):
        try:
            with urllib.request.urlopen(f"{INDEX}/{name}/{version}/json") as response:
                files = json.load(response)["urls"]
        except urllib.error.HTTPError as error:
            raise SystemExit(
                f"{name} {version} is not on PyPI; pass the wheels instead"
            ) from error
        [found] = [
            item["digests"]["sha256"]
            for item in files
            if item["filename"].endswith("-py3-none-any.whl")
        ]
        lines.append(f"{name}=={version} --hash=sha256:{found}")
    return lines


def declare_wheels(directory: Path) -> list[dict[str, str]]:
    declared = []
    for path in sorted(directory.glob("*.whl")):
        name, version = path.name.split("-")[:2]
        declared.append({
            "name": canonical(name),
            "version": version,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    return declared


Published = Callable[[Iterable[str]], list[str]]


def declare_install(
    source: Path,
    wheels: Path | None,
    folder: Path,
    published: Published | None = None,
    profile: str = PROFILE,
) -> dict[str, Any]:
    """Writes the App's `requirements.txt` into `source` and declares it, and the wheels.
    Without wheels, Batten's own distributions are pinned from PyPI at this version, or
    by `published`."""
    lock = _lock.load(profile)
    target = source / "requirements.txt"
    if wheels is None:
        pins = (published or published_wheels)(lock["own"])
        target.write_text(install_file(lock, None, pins))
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
        published = published_wheels(lock["own"])
        target.write_text(install_file(lock, None, published, application=False))
    else:
        target.write_text(install_file(lock, wheels, application=False))
