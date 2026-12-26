"""Write or check the design-time module lock of each host profile.

`write` resolves each profile from the packages' metadata, constrained to the
development lock, and writes `<profile>.json` and its hash-checked install file
`<profile>.txt`. `check` resolves again and fails when the result, the install
file, or the decision record differs from what is committed. Every locked distribution
must have a wheel for every target of its profile; the Databricks profiles include
Linux aarch64, where serverless jobs also run.

The host's start check (`batten.hosting.databricks._lock.differences`) compares
names and versions, and the digest of each installed RECORD with the `records`
read from the locked wheels on PyPI; `pip` and `setuptools` are tooling entries
that may be absent. A profile's `seeded` digests add the RECORD of a tooling
distribution its runtime installs changed (ADR-024, decision 5). To re-derive one,
start an App whose command is

    python -P -c "from batten.hosting.databricks import _lock; print(_lock.installed().records['pip'])"

with the profile installed, and read the digest from the App's log.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.tags import Tag, compatible_tags, cpython_tags, mac_platforms
from packaging.utils import parse_wheel_filename
from wheel_records import annotate, released_entry

ROOT = Path(__file__).resolve().parents[1]
LOCKS = ROOT / "packages/batten-local/src/batten/hosting/locks"
RECORDS = ROOT / "docs/helix/02-design/adr"
DECISION = "ADR-024"
EXCLUDE_NEWER = "2026-12-23T12:00:00Z"
PYTHON = "3.11"
MACOS_VERSION = "14.0"
OWN = {
    "novirhyza-batten-storage": "packages/batten-storage",
    "novirhyza-batten": "packages/batten",
    "novirhyza-batten-local": "packages/batten-local",
    "novirhyza-batten-tether": "packages/batten-tether",
}
LINUX = {f"linux-x86_64-py{PYTHON}": "x86_64-manylinux_2_34"}
LINUX_ARM = {f"linux-aarch64-py{PYTHON}": "aarch64-manylinux_2_34"}
MACOS = {f"darwin-arm64-py{PYTHON}": "aarch64-apple-darwin"}
HOOKS = {"typing-extensions": ("typing_extensions",)}
TOOLING = {"pip": "24.0", "setuptools": "79.0.1"}
PLATFORMS = {
    "linux-x86_64": [
        *(f"manylinux_2_{minor}_x86_64" for minor in range(34, 4, -1)),
        "manylinux2014_x86_64",
        "manylinux2010_x86_64",
        "manylinux1_x86_64",
        "linux_x86_64",
    ],
    "linux-aarch64": [
        *(f"manylinux_2_{minor}_aarch64" for minor in range(34, 16, -1)),
        "manylinux2014_aarch64",
        "linux_aarch64",
    ],
    "darwin-arm64": list(mac_platforms((14, 0), "arm64")),
}
MARKERS = {
    "linux-x86_64": "sys_platform == 'linux' and platform_machine == 'x86_64'",
    "linux-aarch64": "sys_platform == 'linux' and platform_machine == 'aarch64'",
    "darwin-arm64": "sys_platform == 'darwin' and platform_machine == 'arm64'",
}


@dataclass(frozen=True)
class Released:
    name: str
    version: str
    url: str
    sha256: str


@dataclass(frozen=True)
class Profile:
    extras: tuple[str, ...]
    picks: tuple[tuple[str, str], ...]
    targets: dict[str, str]
    seeded: tuple[tuple[str, str], ...] = ()
    released: tuple[Released, ...] = ()
    application: bool = True


UMF_RUNTIME = Released(
    "umf-migration-runtime",
    "0.10.24",
    "https://github.com/DocumentDrivenDX/umf/releases/download/umf-v0.10.24/"
    "umf_migration_runtime-0.10.24-py3-none-any.whl",
    "d308508afa72abcf7aec7ebbcc44f3400a6bf777f4871656c6734e41abead9af",
)


PROFILES = {
    "databricks-apps": Profile(
        ("lakebase", "serving"),
        tuple(
            ("authoring", name) for name in ("umf-access", "umf-codegen", "umf-weft")
        ),
        {**LINUX, **LINUX_ARM},
        (
            (
                "pip",
                "sha256:a4facfe5ccfe447eb3d111dfda112da1fde132e712ef9837cd661177b2b9c380",
            ),
        ),
    ),
    "databricks-operator": Profile(
        ("authoring", "lakebase", "serving"),
        (),
        {**MACOS, **LINUX, **LINUX_ARM},
        released=(UMF_RUNTIME,),
        application=False,
    ),
    "local": Profile(("authoring",), (), {**MACOS, **LINUX}),
}


def roots(profile: Profile) -> list[str]:
    metadata = tomllib.loads(
        (ROOT / OWN["novirhyza-batten-local"] / "pyproject.toml").read_text()
    )
    extras = metadata["project"]["optional-dependencies"]
    picked = [
        requirement
        for extra, name in profile.picks
        for requirement in extras[extra]
        if re.split(r"[\[<>=!~; ]", requirement, maxsplit=1)[0] == name
    ]
    local = (
        f"novirhyza-batten-local[{','.join(profile.extras)}]"
        if profile.extras
        else "novirhyza-batten-local"
    )
    return [local, *picked]


def requirements_in(profile: Profile) -> str:
    own = [
        str(ROOT / path)
        for name, path in OWN.items()
        if name != "novirhyza-batten-local"
    ]
    local = str(ROOT / OWN["novirhyza-batten-local"])
    if profile.extras:
        local += f"[{','.join(profile.extras)}]"
    tooling = [f"{name}=={version}" for name, version in TOOLING.items()]
    return "\n".join([*own, local, *roots(profile)[1:], *tooling]) + "\n"


def parse_compiled(text: str) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    for raw in text.splitlines():
        line = raw.strip().rstrip("\\").strip()
        if (
            not line
            or line.startswith("#")
            or "==" not in line
            and not line.startswith("--hash=")
        ):
            current = None
            continue
        if line.startswith("--hash="):
            if current is not None:
                current["hashes"].append(line.removeprefix("--hash="))
            continue
        name, version = line.split("==", 1)
        current = {
            "name": canonical(name.split("[")[0]),
            "version": version.strip(),
            "hashes": [],
        }
        found[current["name"]] = current
    return found


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def compile_target(profile: Profile, platform: str, constraints: Path) -> str:
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "requirements.in"
        source.write_text(requirements_in(profile))
        return subprocess.run(
            [
                "uv",
                "pip",
                "compile",
                str(source),
                "--constraints",
                str(constraints),
                "--python-platform",
                platform,
                "--python-version",
                PYTHON,
                "--exclude-newer",
                EXCLUDE_NEWER,
                "--only-binary",
                ":all:",
                "--generate-hashes",
                "--no-header",
                "--no-annotate",
                "--quiet",
            ],
            cwd=ROOT,
            check=True,
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "MACOSX_DEPLOYMENT_TARGET": MACOS_VERSION},
        ).stdout


def development_pins(directory: Path) -> Path:
    pins = subprocess.run(
        [
            "uv",
            "export",
            "--locked",
            "--all-packages",
            "--all-groups",
            "--all-extras",
            "--no-hashes",
            "--no-emit-workspace",
            "--no-header",
            "--no-annotate",
            "--quiet",
        ],
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout
    path = directory / "constraints.txt"
    path.write_text(pins)
    return path


def supported(where: str) -> set[Tag]:
    python = tuple(int(part) for part in where.rsplit("-py", 1)[1].split("."))
    platforms = PLATFORMS[where.rsplit("-py", 1)[0]]
    interpreter = f"cp{python[0]}{python[1]}"
    return {
        *cpython_tags(python, platforms=platforms),
        *compatible_tags(python, interpreter, platforms),
    }


Wheels = dict[tuple[str, str], dict[str, str]]


def development_wheels() -> Wheels:
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    return {
        (canonical(package["name"]), package.get("version", "")): {
            wheel["hash"]: wheel["url"].rsplit("/", 1)[1]
            for wheel in package.get("wheels", ())
        }
        for package in lock.get("package", ())
    }


def installable(item: dict[str, Any], where: str, wheels: Wheels) -> list[str]:
    known = wheels.get((item["name"], item["version"]))
    if not known:
        return item["hashes"]
    tags = supported(where)
    return [
        digest
        for digest in item["hashes"]
        if digest in known and set(parse_wheel_filename(known[digest])[3]) & tags
    ]


def merge(
    name: str,
    profile: Profile,
    compiled: dict[str, str],
    wheels: Wheels | None = None,
    decision: str = DECISION,
) -> dict[str, Any]:
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    for where, text in compiled.items():
        for item in parse_compiled(text).values():
            if wheels is not None:
                item["hashes"] = installable(item, where, wheels)
                if not item["hashes"]:
                    raise ValueError(
                        f"{item['name']} {item['version']} publishes no wheel for {where}"
                    )
            key = (item["name"], item["version"])
            entry = entries.setdefault(
                key, {"name": key[0], "version": key[1], "targets": [], "hashes": set()}
            )
            entry["targets"].append(where)
            entry["hashes"].update(item["hashes"])
    distributions = []
    for key in sorted(entries):
        entry = entries[key]
        record = {**entry, "hashes": sorted(entry["hashes"])}
        if key[0] in HOOKS:
            record["hooks"] = list(HOOKS[key[0]])
        if key[0] in TOOLING:
            record["tooling"] = True
        distributions.append(record)
    return {
        "profile": name,
        "decision": decision,
        "python": PYTHON,
        "excludeNewer": EXCLUDE_NEWER,
        "roots": roots(profile),
        "targets": profile.targets,
        "own": sorted(OWN),
        "distributions": distributions,
    }


def resolve(name: str, profile: Profile, decision: str = DECISION) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as work:
        constraints = development_pins(Path(work))
        compiled = {
            where: compile_target(profile, platform, constraints)
            for where, platform in profile.targets.items()
        }
    lock = merge(name, profile, compiled, development_wheels(), decision)
    annotate(lock, OWN)
    if profile.released:
        lock["distributions"] = sorted(
            [
                *lock["distributions"],
                *(
                    released_entry(lock, item.name, item.version, item.url, item.sha256)
                    for item in profile.released
                ),
            ],
            key=lambda entry: (entry["name"], entry["version"]),
        )
    seeded = dict(profile.seeded)
    for entry in lock["distributions"]:
        if entry["name"] in seeded:
            entry["records"] = sorted({*entry["records"], seeded[entry["name"]]})
    return lock


def encode(lock: dict[str, Any]) -> bytes:
    return (json.dumps(lock, indent=2) + "\n").encode()


def marker(lock: dict[str, Any], entry: dict[str, Any]) -> str:
    if len(entry["targets"]) == len(lock["targets"]):
        return ""
    found = sorted({MARKERS[where.rsplit("-py", 1)[0]] for where in entry["targets"]})
    return " ; " + " or ".join(f"({item})" for item in found)


def install_file(
    lock: dict[str, Any], wheels: Path | None = None, published: Sequence[str] = ()
) -> str:
    """`wheels` are installed from files; `published` are lines for wheels on PyPI.
    A profile without an application takes only Batten's own wheels from `wheels`."""
    lines = ["--only-binary :all:", "--require-hashes"]
    own = {name.replace("-", "_") for name in OWN}
    for path in sorted(wheels.glob("*.whl")) if wheels else ():
        profile = PROFILES.get(lock["profile"])
        if profile and not profile.application and path.name.split("-")[0] not in own:
            continue
        lines.append(
            f"./wheels/{path.name} --hash=sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"
        )
    lines.extend(published)
    for entry in lock["distributions"]:
        hashes = "".join(f" \\\n    --hash={item}" for item in entry["hashes"])
        lines.append(
            f"{entry['name']}=={entry['version']}{marker(lock, entry)}{hashes}"
        )
    return "\n".join(lines) + "\n"


def recorded(lock: dict[str, Any], raw: bytes, records: Path = RECORDS) -> bool:
    digest = f"sha256:{hashlib.sha256(raw).hexdigest()}"
    return any(
        f"`{lock['profile']}`" in line and digest in line
        for path in records.glob(f"{lock['decision']}-*.md")
        for line in path.read_text().splitlines()
    )


def problems(
    name: str, raw: bytes, fresh: dict[str, Any], install: str, records: Path = RECORDS
) -> list[str]:
    lock = json.loads(raw)
    found = []
    if lock != fresh:
        found.append(
            f"{name}: the lock differs from the packages' metadata; run `python scripts/host_locks.py write`"
        )
    if install != install_file(lock):
        found.append(f"{name}: {name}.txt is not the install file of {name}.json")
    if not recorded(lock, raw, records):
        found.append(
            f"{name}: no decision record {lock['decision']} approves sha256 of {name}.json"
        )
    for module, entry in (
        (m, e) for e in lock["distributions"] for m in e.get("hooks", ())
    ):
        if entry["targets"] != list(lock["targets"]):
            found.append(f"{name}: hook module {module} is not locked on every target")
    return found


def main() -> None:
    sys.path.append(str(ROOT / OWN["novirhyza-batten-local"] / "src"))
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("write", "check", "requirements"))
    parser.add_argument("profile", nargs="?")
    parser.add_argument("--wheels", type=Path)
    args = parser.parse_args()
    if args.command == "requirements":
        sys.stdout.write(
            install_file(
                json.loads((LOCKS / f"{args.profile}.json").read_bytes()), args.wheels
            )
        )
        return
    errors = []
    for name, profile in PROFILES.items():
        path = LOCKS / f"{name}.json"
        decision = (
            json.loads(path.read_bytes())["decision"] if path.exists() else DECISION
        )
        fresh = resolve(name, profile, decision)
        if args.command == "write":
            (LOCKS / f"{name}.json").write_bytes(encode(fresh))
            (LOCKS / f"{name}.txt").write_text(install_file(fresh))
            print(f"`{name}` sha256:{hashlib.sha256(encode(fresh)).hexdigest()}")
            continue
        raw = (LOCKS / f"{name}.json").read_bytes()
        errors += problems(name, raw, fresh, (LOCKS / f"{name}.txt").read_text())
    if errors:
        sys.exit("\n".join(errors))


if __name__ == "__main__":
    main()
