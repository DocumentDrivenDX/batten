from __future__ import annotations

import json
import platform
import re
import sys
import sysconfig
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.metadata import Distribution, distributions
from importlib.util import find_spec
from pathlib import Path
from typing import Any

LOCKS = Path(__file__).resolve().parent.parent / "locks"
OWN_PACKAGE = "batten"
SCRIPTS = "<scripts>/"
OUTSIDE = "<outside>/"


@dataclass(frozen=True)
class Installed:
    target: str
    distributions: dict[str, str]
    direct: frozenset[str] = field(default_factory=frozenset)
    problems: tuple[str, ...] = ()
    archives: Mapping[str, str] = field(default_factory=dict)
    layouts: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    owners: Mapping[str, frozenset[str]] = field(default_factory=dict)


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
    return [
        f"sys.path entry {entry or '(empty)'} is not the standard library or the environment's site-packages"
        for entry in sys.path
        if Path(entry or ".").resolve() not in allowed
    ]


def unowned(owned: set[tuple[Path, str]]) -> list[str]:
    return [
        f"{entry.name} in {home} belongs to no installed distribution"
        for home in site_dirs()
        if home.is_dir()
        for entry in sorted(home.iterdir())
        if entry.name != "__pycache__" and (home, entry.name) not in owned
    ]


def archive_sha256(raw: str) -> str | None:
    try:
        info = json.loads(raw).get("archive_info")
    except (ValueError, AttributeError):
        return None
    if not isinstance(info, dict):
        return None
    hashes = info.get("hashes")
    if isinstance(hashes, dict) and isinstance(hashes.get("sha256"), str):
        return hashes["sha256"]
    given = info.get("hash")
    if isinstance(given, str) and given.startswith("sha256="):
        return given.removeprefix("sha256=")
    return None


def safe_path() -> bool:
    return bool(sys.flags.safe_path)


def scripts_dir() -> Path:
    return Path(sysconfig.get_paths()["scripts"]).resolve()


def layout(dist: Distribution, home: Path, scripts: Path) -> tuple[str, ...]:
    paths = []
    for file in dist.files or ():
        where = (home / file).resolve()
        if where.is_relative_to(home):
            paths.append(where.relative_to(home).as_posix())
        elif where.is_relative_to(scripts):
            paths.append(SCRIPTS + where.relative_to(scripts).as_posix())
        else:
            paths.append(OUTSIDE + where.as_posix())
    return tuple(sorted(paths))


def installed() -> Installed:
    found: dict[str, str] = {}
    direct: set[str] = set()
    archives: dict[str, str] = {}
    layouts: dict[str, tuple[str, ...]] = {}
    owners: dict[str, set[str]] = {}
    problems: list[str] = []
    if not safe_path():
        problems.append(
            "the host was not started with python -P; the working directory or script directory is on sys.path"
        )
    problems.extend(path_problems())
    owned: set[tuple[Path, str]] = set()
    scripts = scripts_dir()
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
        layouts[key] = layout(dist, home, scripts)
        for top in {path.split("/", 1)[0] for path in layouts[key]}:
            owners.setdefault(top, set()).add(key)
        url = dist.read_text("direct_url.json")
        if url is not None:
            direct.add(key)
            if (sha256 := archive_sha256(url)) is not None:
                archives[key] = sha256
        problems.extend(shadowed(key, dist))
    problems.extend(unowned(owned))
    return Installed(
        target(),
        found,
        frozenset(direct),
        tuple(problems),
        archives,
        layouts,
        {top: frozenset(names) for top, names in owners.items()},
    )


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


def module_name(name: str) -> str:
    return name.replace("-", "_")


STARTUP = {"sitecustomize", "usercustomize"}


@dataclass(frozen=True)
class Names:
    tops: frozenset[str]
    stems: bool
    group: frozenset[str] | None
    scripts: bool


def own_entry(name: str, path: str, names: Names) -> bool:
    first, _, rest = path.partition("/")
    if first.endswith(".dist-info"):
        return canonical(first.removesuffix(".dist-info").rsplit("-", 1)[0]) == name
    if first == "__pycache__":
        return rest.split(".", 1)[0] in {top.split(".", 1)[0] for top in names.tops}
    if first in names.tops:
        return True
    return names.stems and not rest and first.split(".", 1)[0] in names.tops


def foreign(name: str, found: Installed, names: Names) -> list[str]:
    problems: set[str] = set()
    listed = ", ".join(sorted(names.tops)) or "none"
    for path in found.layouts.get(name, ()):
        top = path.split("/", 1)[0]
        if path.startswith(SCRIPTS) and names.scripts:
            continue
        if path.startswith((SCRIPTS, OUTSIDE)):
            problems.add(
                f"{name} installs {path.split('/', 1)[1]} outside site-packages"
            )
        elif path.endswith(".pth") and path not in names.tops:
            problems.add(f"{name} installs the path file {path}")
        elif not own_entry(name, path, names):
            problems.add(f"{name} installs {top} outside its own names ({listed})")
        elif (
            names.group is not None
            and top != "__pycache__"
            and not top.endswith(".dist-info")
            and (others := found.owners.get(top, frozenset()) - names.group)
        ):
            problems.add(f"{top} of {name} also belongs to {', '.join(sorted(others))}")
    return sorted(problems)


def declared(
    lock: dict[str, Any], found: Installed, wheels: tuple[Wheel, ...]
) -> list[str]:
    own = frozenset(lock["own"])
    have = found.distributions
    problems = [
        f"{wheel.name} was not installed from the declared wheel"
        for wheel in wheels
        if wheel.name in have
        and (
            have[wheel.name] != wheel.version
            or found.archives.get(wheel.name) != wheel.sha256
        )
    ]
    names = {
        entry["name"]: Names(frozenset(entry.get("top", ())), False, None, True)
        for entry in lock["distributions"]
    }
    names |= dict.fromkeys(own, Names(frozenset({OWN_PACKAGE}), True, own, True))
    names |= {
        wheel.name: Names(
            frozenset({module_name(wheel.name)}), True, frozenset({wheel.name}), False
        )
        for wheel in wheels
        if wheel.name not in own
    }
    for name in sorted(have.keys() & names.keys()):
        problems += foreign(name, found, names[name])
    return problems


def differences(
    lock: dict[str, Any], found: Installed, wheels: tuple[Wheel, ...] = ()
) -> list[str]:
    want = expected(lock, found.target)
    if want is None:
        return [f"{found.target} is not a locked target"]
    have = found.distributions
    tooling = {e["name"] for e in lock["distributions"] if e.get("tooling")}
    own = have.get("novirhyza-batten-local", "the host's version")
    apps = [wheel for wheel in wheels if wheel.name not in lock["own"]]
    if len(apps) > 1:
        return ["more than one application wheel is declared"]
    if apps and apps[0].name in want:
        return [f"the application wheel {apps[0].name} is a locked distribution"]
    if apps and module_name(apps[0].name) in STARTUP:
        return [
            f"the application wheel {apps[0].name} is a module the interpreter runs at start"
        ]
    want = {
        **want,
        **dict.fromkeys(lock["own"], own),
        **{app.name: app.version for app in apps},
    }
    moved = [
        f"{name} {have.get(name, 'absent')} (locked {want.get(name, 'absent')})"
        for name in sorted(want.keys() | have.keys())
        if want.get(name) != have.get(name)
        and not (name in tooling and name not in have)
    ]
    direct = sorted(found.direct - {wheel.name for wheel in wheels})
    return [
        *moved,
        *(f"{name} installed from a file that is not declared" for name in direct),
        *declared(lock, found, wheels),
        *found.problems,
    ]


def load(profile: str) -> dict[str, Any]:
    return json.loads(read(profile))
