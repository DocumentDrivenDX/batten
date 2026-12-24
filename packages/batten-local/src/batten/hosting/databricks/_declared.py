"""The wheels and install file an application declares (ADR-024)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Wheel:
    name: str
    version: str
    sha256: str


def declared_wheel(value: object) -> Wheel:
    if not isinstance(value, dict) or set(value) != {"name", "version", "sha256"}:
        raise ValueError("unsupported wheel declaration")
    name, version, sha256 = value["name"], value["version"], value["sha256"]
    if (
        not isinstance(name, str)
        or name != canonical(name)
        or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name)
        or not isinstance(version, str)
        or not re.fullmatch(r"[A-Za-z0-9.+!-]+", version)
        or not isinstance(sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", sha256)
    ):
        raise ValueError("unsupported wheel declaration")
    return Wheel(name, version, sha256)


def declared_wheels(value: object) -> tuple[Wheel, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not value or len(value) > 16:
        raise ValueError("unsupported wheel declaration")
    wheels = tuple(declared_wheel(item) for item in value)
    if len({wheel.name for wheel in wheels}) != len(wheels):
        raise ValueError("a wheel is declared twice")
    return wheels


@dataclass(frozen=True)
class Install:
    path: Path
    sha256: str


def declared_install(value: object, directory: Path) -> Install | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"path", "sha256"}:
        raise ValueError("unsupported install file declaration")
    path, sha256 = value["path"], value["sha256"]
    if (
        not isinstance(path, str)
        or not re.fullmatch(r"[A-Za-z0-9._/-]{1,256}", path)
        or path.startswith("/")
        or not isinstance(sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", sha256)
    ):
        raise ValueError("unsupported install file declaration")
    return Install(directory / path, sha256)


def install_problems(install: Install | None) -> list[str]:
    if install is None:
        return ["the deployment declares no install file"]
    try:
        raw = install.path.read_bytes()
    except OSError:
        return [f"the declared install file {install.path} is missing"]
    if hashlib.sha256(raw).hexdigest() != install.sha256:
        return [f"{install.path} is not the declared install file"]
    return []
