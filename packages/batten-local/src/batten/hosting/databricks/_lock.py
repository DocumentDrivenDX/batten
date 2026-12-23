from __future__ import annotations

import json
import platform
import re
import sys
import sysconfig
from dataclasses import dataclass, field
from importlib.metadata import Distribution, distributions
from importlib.util import find_spec
from pathlib import Path
from typing import Any

LOCKS = Path(__file__).resolve().parent.parent / "locks"


@dataclass(frozen=True)
class Installed:
    target: str
    distributions: dict[str, str]
    direct: frozenset[str] = field(default_factory=frozenset)
    problems: tuple[str, ...] = ()


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def target() -> str:
    python = f"{sys.version_info[0]}.{sys.version_info[1]}"
    return f"{sys.platform}-{platform.machine().lower()}-py{python}"


def read(profile: str) -> bytes:
    return (LOCKS / f"{profile}.json").read_bytes()


def modules(dist: Distribution) -> set[str]:
    names: set[str] = set()
    for file in dist.files or ():
        top = file.parts[0]
        if len(file.parts) == 1 and file.suffix == ".pth":
            continue
        if top.endswith((".dist-info", ".egg-info", ".data")) or top in {
            "__pycache__",
            "..",
        }:
            continue
        names.add(top.split(".")[0])
    return {name for name in names if name.isidentifier()}


def shadowed(name: str, dist: Distribution) -> list[str]:
    home = Path(str(dist.locate_file(""))).resolve()
    found: list[str] = []
    if dist.files is None:
        return [f"{name} has no RECORD, so its modules cannot be checked"]
    for module in sorted(modules(dist)):
        try:
            spec = find_spec(module)
        except (ImportError, ValueError) as error:
            found.append(f"{module} of {name} cannot be located: {error}")
            continue
        if spec is None:
            continue
        where = [Path(p) for p in spec.submodule_search_locations or ()]
        if spec.origin and spec.has_location:
            where.append(Path(spec.origin))
        if not all(home in (p.resolve(), *p.resolve().parents) for p in where):
            found.append(f"{module} of {name} resolves outside {home}")
    return found


def site_dirs() -> list[Path]:
    paths = sysconfig.get_paths()
    return sorted({Path(paths["purelib"]).resolve(), Path(paths["platlib"]).resolve()})


def allowed_paths() -> set[Path]:
    base = sysconfig.get_paths(
        vars={"base": sys.base_prefix, "platbase": sys.base_exec_prefix}
    )
    stdlib = Path(base["platstdlib"]).resolve()
    version = f"python{sys.version_info[0]}{sys.version_info[1]}.zip"
    return {
        Path(base["stdlib"]).resolve(),
        stdlib,
        (stdlib / "lib-dynload").resolve(),
        (Path(sys.base_prefix) / "lib" / version).resolve(),
        *site_dirs(),
    }


def path_problems() -> list[str]:
    allowed = allowed_paths()
    found = [
        f"sys.path entry {entry or '(empty)'} is not the standard library or the environment's site-packages"
        for entry in sys.path
        if Path(entry or ".").resolve() not in allowed
    ]
    for name in ("sitecustomize", "usercustomize"):
        origin = getattr(sys.modules.get(name), "__file__", None)
        if origin and Path(origin).resolve().parent not in allowed:
            found.append(f"{name} was loaded from {origin}")
    return found


def unowned(owned: set[tuple[Path, str]]) -> list[str]:
    return [
        f"{entry.name} in {home} belongs to no installed distribution"
        for home in site_dirs()
        if home.is_dir()
        for entry in sorted(home.iterdir())
        if entry.name != "__pycache__" and (home, entry.name) not in owned
    ]


def safe_path() -> bool:
    return bool(sys.flags.safe_path)


def installed() -> Installed:
    found: dict[str, str] = {}
    direct: set[str] = set()
    problems: list[str] = []
    if not safe_path():
        problems.append(
            "the host was not started with python -P; the working directory or script directory is on sys.path"
        )
    problems.extend(path_problems())
    owned: set[tuple[Path, str]] = set()
    for dist in distributions():
        home = Path(str(dist.locate_file(""))).resolve()
        owned.update((home, file.parts[0]) for file in dist.files or ())
        name = dist.metadata["Name"]
        if not name:
            continue
        key = canonical(name)
        if key in found:
            problems.append(f"{key} is installed twice ({found[key]}, {dist.version})")
            continue
        found[key] = dist.version
        if dist.read_text("direct_url.json") is not None:
            direct.add(key)
        problems.extend(shadowed(key, dist))
    problems.extend(unowned(owned))
    return Installed(target(), found, frozenset(direct), tuple(problems))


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
    tooling = {e["name"] for e in lock["distributions"] if e.get("tooling")}
    own = have.get("novirhyza-batten-local", "the host's version")
    want = {**want, **dict.fromkeys(lock["own"], own)}
    moved = [
        f"{name} {have.get(name, 'absent')} (locked {want.get(name, 'absent')})"
        for name in sorted(want.keys() | have.keys())
        if want.get(name) != have.get(name)
        and not (name in tooling and name not in have)
    ]
    direct = sorted(found.direct - set(lock["own"]))
    return [
        *moved,
        *(f"{name} installed from a direct URL" for name in direct),
        *found.problems,
    ]


def load(profile: str) -> dict[str, Any]:
    return json.loads(read(profile))
