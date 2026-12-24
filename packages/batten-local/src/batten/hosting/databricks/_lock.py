from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import platform
import re
import sys
import sysconfig
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from importlib.metadata import Distribution, FileHash, PackagePath, distributions
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from ._declared import Wheel, canonical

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
    records: Mapping[str, str] = field(default_factory=dict)


def target() -> str:
    python = f"{sys.version_info[0]}.{sys.version_info[1]}"
    return f"{sys.platform}-{platform.machine().lower()}-py{python}"


def read(profile: str) -> bytes:
    return (LOCKS / f"{profile}.json").read_bytes()


def listed(dist: Distribution) -> list[PackagePath] | None:
    text = dist.read_text("RECORD")
    if text is None:
        return None
    files = []
    for path, digest, *_ in csv.reader(text.splitlines()):
        file = PackagePath(path)
        file.hash = FileHash(digest) if digest else None
        file.dist = dist
        files.append(file)
    return files


def modules(files: list[PackagePath]) -> set[str]:
    names: set[str] = set()
    for file in files:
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
    files = listed(dist)
    if files is None:
        return [f"{name} has no RECORD, so its modules cannot be checked"]
    for module in sorted(modules(files)):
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


PIP_WRITTEN = {"RECORD", "INSTALLER", "REQUESTED", "direct_url.json"}


def compiled(path: str) -> bool:
    return path.endswith(".pyc") and "__pycache__" in path.split("/")


def manifest(entries: Iterable[tuple[str, str]]) -> str:
    """The digest of a wheel's files: what pip writes itself (the bytecode, the scripts,
    `RECORD`, `INSTALLER`, `REQUESTED`, `direct_url.json`) is left out on both sides."""
    kept = sorted(
        f"{path},{digest}"
        for path, digest in entries
        if not compiled(path)
        and not path.startswith("../")
        and not (
            path.split("/")[0].endswith(".dist-info")
            and path.split("/")[-1] in PIP_WRITTEN | {"RECORD.jws", "RECORD.p7s"}
        )
    )
    return f"sha256:{hashlib.sha256(chr(10).join(kept).encode()).hexdigest()}"


def file_digest(path: Path) -> str | None:
    try:
        digest = hashlib.sha256(path.read_bytes()).digest()
    except OSError:
        return None
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def verified(name: str, files: list[PackagePath], home: Path) -> list[str]:
    problems = []
    paths = {str(file) for file in files}
    for file in files:
        path = str(file)
        if compiled(path):
            parts = path.split("/")
            source = "/".join([*parts[:-2], parts[-1].split(".", 1)[0] + ".py"])
            if source not in paths:
                problems.append(f"{path} of {name} is bytecode without its source")
    hashed = [
        (file, f"{file.hash.mode}={file.hash.value}") for file in files if file.hash
    ]
    with ThreadPoolExecutor() as pool:
        digests = pool.map(lambda pair: file_digest(home / pair[0]), hashed)
        for (file, expected), digest in zip(hashed, digests, strict=True):
            if digest != expected:
                problems.append(f"{file} of {name} differs from its RECORD")
    return problems


def unowned(owned: set[tuple[Path, str]], listed: set[Path]) -> list[str]:
    found = [
        f"{entry.name} in {home} belongs to no installed distribution"
        for home in site_dirs()
        if home.is_dir()
        for entry in sorted(home.iterdir())
        if entry.name != "__pycache__" and (home, entry.name) not in owned
    ]
    for home in site_dirs():
        for folder, _, files in os.walk(home):
            for item in sorted(files):
                path = Path(folder, item).resolve()
                top = path.relative_to(home).parts[0]
                if (
                    path not in listed
                    and (home, top) in owned
                    and not cached(path, listed)
                ):
                    found.append(f"{path} is listed in no distribution's RECORD")
    return found


def cached(path: Path, listed: set[Path]) -> bool:
    source = path.parent.parent / (path.name.split(".", 1)[0] + ".py")
    return (
        path.suffix == ".pyc" and path.parent.name == "__pycache__" and source in listed
    )


SCRIPT_GROUPS = {"console_scripts", "gui_scripts"}
INTERPRETER = re.compile(r"python[0-9.]*")


def outside(
    name: str, dist: Distribution, files: list[PackagePath], home: Path
) -> list[str]:
    scripts = scripts_dir()
    allowed = {
        point.name
        for point in dist.entry_points
        if point.group in SCRIPT_GROUPS and not INTERPRETER.fullmatch(point.name)
    }
    if name == "pip" and "pip" in allowed:
        # pip writes its own versioned scripts for the running interpreter:
        # https://github.com/pypa/pip/blob/24.0/src/pip/_internal/operations/install/wheel.py#L283
        major, minor = sys.version_info[:2]
        allowed |= {f"pip{major}", f"pip{major}.{minor}"}
    problems = []
    for file in files:
        where = (home / file).resolve()
        if where.is_relative_to(home):
            continue
        if where.parent != scripts or where.name not in allowed:
            problems.append(
                f"{file} of {name} is outside site-packages and not one of its entry-point scripts"
            )
    return problems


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


def layout(files: list[PackagePath], home: Path, scripts: Path) -> tuple[str, ...]:
    paths = []
    for file in files:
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
    files: dict[Path, str] = {}
    records: dict[str, str] = {}
    scripts = scripts_dir()
    for dist in distributions():
        home = Path(str(dist.locate_file(""))).resolve()
        entries = listed(dist) or []
        owned.update((home, file.parts[0]) for file in entries)
        name = dist.metadata["Name"]
        if not name:
            continue
        key = canonical(name)
        if key in found:
            problems.append(f"{key} is installed twice ({found[key]}, {dist.version})")
            continue
        found[key] = dist.version
        for file in entries:
            where = (home / file).resolve()
            if where in files:
                both = " and ".join(sorted({files[where], key}))
                problems.append(f"{file} belongs to {both}")
            files[where] = key
        records[key] = manifest(
            (str(file), f"{file.hash.mode}={file.hash.value}" if file.hash else "")
            for file in entries
        )
        problems += [*verified(key, entries, home), *outside(key, dist, entries, home)]
        layouts[key] = layout(entries, home, scripts)
        for top in {path.split("/", 1)[0] for path in layouts[key]}:
            owners.setdefault(top, set()).add(key)
        url = dist.read_text("direct_url.json")
        if url is not None:
            direct.add(key)
            if (sha256 := archive_sha256(url)) is not None:
                archives[key] = sha256
        problems.extend(shadowed(key, dist))
    problems.extend(unowned(owned, set(files)))
    return Installed(
        target(),
        found,
        frozenset(direct),
        tuple(problems),
        archives,
        layouts,
        {top: frozenset(names) for top, names in owners.items()},
        records,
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
    package: str
    group: frozenset[str]


def own_entry(name: str, path: str, names: Names) -> bool:
    first, _, rest = path.partition("/")
    if first.endswith(".dist-info"):
        return canonical(first.removesuffix(".dist-info").rsplit("-", 1)[0]) == name
    if first == "__pycache__":
        return rest.split(".", 1)[0] == names.package
    return first == names.package or (
        not rest and first.split(".", 1)[0] == names.package
    )


def foreign(name: str, found: Installed, names: Names) -> list[str]:
    problems: set[str] = set()
    for path in found.layouts.get(name, ()):
        top = path.split("/", 1)[0]
        if path.startswith((SCRIPTS, OUTSIDE)):
            continue
        if path.endswith(".pth"):
            problems.add(f"{name} installs the path file {path}")
        elif not own_entry(name, path, names):
            problems.add(
                f"{name} installs {top} outside its own package {names.package}"
            )
        elif (
            top != "__pycache__"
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
    problems += [
        f"{entry['name']} differs from its locked wheel"
        for entry in lock["distributions"]
        if entry["name"] in found.records
        and found.records[entry["name"]] not in entry["records"]
    ]
    names = dict.fromkeys(own, Names(OWN_PACKAGE, own))
    names |= {
        wheel.name: Names(module_name(wheel.name), frozenset({wheel.name}))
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
