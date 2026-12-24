"""Install the `databricks-apps` profile as an App does and run the host's start check (ADR-024).

Builds Batten's wheels and a fabricated application wheel, writes the hash-checked install
file, installs it with pip into a fresh environment, and runs the start check under
`python -P` with every wheel declared by its hash. Then it is refused: without the
application's declaration, with another hash, without Batten's declarations, and after
reinstalling an application wheel that vendors `six.py`, one that ships a `.pth` file, a
Batten wheel that also carries a `requests` package, an application wheel that
overwrites a file of `fastapi`, and two published wheels repacked and taken with
`--find-links`, so that pip writes no `direct_url.json`: `sniffio` with a changed
`sniffio/_impl.py`, and `opentelemetry-sdk` that also writes a file of
`opentelemetry-api` and adds `opentelemetry/six.py`. Runs only on the lock's target, Linux x86_64 with
Python 3.11.
"""

from __future__ import annotations

import base64
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from host_locks import LOCKS, OWN, ROOT, install_file
from packaging.utils import canonicalize_name, parse_wheel_filename

APP = ("example-app", "example_app", "1.0")
CHECK = """
import json, sys
from batten.hosting.databricks import _deployment, _lock
_deployment.check_installed(tuple(_lock.Wheel(*item) for item in json.loads(sys.argv[1])))
"""


def record_line(name: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return f"{name},sha256={digest.decode()},{len(data)}"


def pack(path: Path, files: dict[str, bytes]) -> Path:
    info = next(item.split("/")[0] for item in files if ".dist-info/" in item)
    files = {k: v for k, v in files.items() if k != f"{info}/RECORD"}
    record = [record_line(item, data) for item, data in files.items()]
    files[f"{info}/RECORD"] = ("\n".join([*record, f"{info}/RECORD,,"]) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for item, data in files.items():
            archive.writestr(zipfile.ZipInfo(item, (2026, 1, 1, 0, 0, 0)), data)
    return path


def application_wheel(directory: Path, extra: dict[str, bytes] | None = None) -> Path:
    name, module, version = APP
    info = f"{module}-{version}.dist-info"
    files = {
        f"{module}/__init__.py": b"",
        f"{info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            "Requires-Dist: novirhyza-batten-local\n"
        ).encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: apps_profile\n"
        b"Root-Is-Purelib: true\nTag: py3-none-any\n",
        **(extra or {}),
    }
    return pack(directory / f"{module}-{version}-py3-none-any.whl", files)


def from_links(python: Path, wheel: Path, requirement: str) -> None:
    subprocess.run(
        [str(python), "-m", "pip", "install", "--quiet", "--no-deps"]
        + ["--force-reinstall", "--no-index", "--find-links", str(wheel.parent)]
        + [requirement],
        check=True,
    )


TIMED = """
import time
started = time.perf_counter()
from batten.hosting.databricks import _lock
found = _lock.installed()
print(f"{time.perf_counter() - started:.2f}s for {len(found.distributions)} distributions")
"""


def repacked(source: Path, directory: Path, extra: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(source) as archive:
        files = {item: archive.read(item) for item in archive.namelist()}
    return pack(directory / source.name, {**files, **extra})


def declaration(path: Path) -> list[str]:
    name, version, _, _ = parse_wheel_filename(path.name)
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    return [str(canonicalize_name(name)), str(version), sha256]


def check(python: Path, wheels: list[Path]) -> subprocess.CompletedProcess[str]:
    declared = json.dumps([declaration(path) for path in wheels])
    return subprocess.run(
        [str(python), "-P", "-c", CHECK, declared], capture_output=True, text=True
    )


def reinstall(python: Path, wheel: Path) -> None:
    subprocess.run(
        [str(python), "-m", "pip", "install", "--quiet", "--no-deps"]
        + ["--force-reinstall", str(wheel)],
        check=True,
    )


def refuse(label: str, result: subprocess.CompletedProcess[str], expected: str) -> None:
    if result.returncode == 0 or expected not in result.stderr:
        sys.exit(
            f"apps_profile: the start check {label} did not refuse\n{result.stderr}"
        )


def tampered_published(python: Path, root: Path, wheels: list[Path]) -> None:
    site = Path(
        subprocess.run(
            [
                str(python),
                "-c",
                "import sysconfig; print(sysconfig.get_paths()['purelib'])",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )
    composite = "opentelemetry/propagators/composite.py"
    for label, requirement, changes, expected in (
        (
            "with a locked name whose code changed under its own names",
            "sniffio==1.3.1",
            {
                "sniffio/_impl.py": (site / "sniffio/_impl.py").read_bytes()
                + b"# changed\n"
            },
            ["sniffio differs from its locked wheel"],
        ),
        (
            "with a namespace sibling that overwrites another's file",
            "opentelemetry-sdk==1.45.2",
            {
                composite: (site / composite).read_bytes(),
                "opentelemetry/six.py": b"",
            },
            [
                "opentelemetry-sdk differs from its locked wheel",
                f"{composite} belongs to",
            ],
        ),
    ):
        published = root / "published" / requirement
        subprocess.run(
            [str(python), "-m", "pip", "download", "--quiet", "--no-deps"]
            + ["--only-binary", ":all:", "-d", str(published), requirement],
            check=True,
        )
        wheel = repacked(
            next(published.glob("*.whl")), root / "tampered" / requirement, changes
        )
        from_links(python, wheel, requirement)
        for text in expected:
            refuse(label, check(python, wheels), text)


def main() -> None:
    if (sys.platform, platform.machine(), sys.version_info[:2]) != (
        "linux",
        "x86_64",
        (3, 11),
    ):
        sys.exit("apps_profile: runs only on Linux x86_64 with Python 3.11")
    lock = json.loads((LOCKS / "databricks-apps.json").read_bytes())
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        wheels = root / "wheels"
        for package in OWN.values():
            subprocess.run(
                [
                    "uv",
                    "build",
                    "--wheel",
                    str(ROOT / package),
                    "--out-dir",
                    str(wheels),
                ],
                check=True,
            )
        own = sorted(wheels.glob("*.whl"))
        app = application_wheel(wheels)
        (root / "requirements.txt").write_text(install_file(lock, wheels))
        subprocess.run([sys.executable, "-m", "venv", str(root / "app")], check=True)
        python = root / "app" / "bin" / "python"
        subprocess.run(
            [str(python), "-m", "pip", "install", "--quiet", "-r", "requirements.txt"],
            cwd=root,
            check=True,
        )
        passed = check(python, [*own, app])
        if passed.returncode != 0:
            sys.exit(f"apps_profile: the start check refused\n{passed.stderr}")
        timed = subprocess.run(
            [str(python), "-P", "-c", TIMED], capture_output=True, text=True, check=True
        )
        print(
            f"apps_profile: reading and hashing the environment took {timed.stdout.strip()}"
        )
        refuse(
            "without the declaration",
            check(python, own),
            "example-app 1.0 (locked absent)",
        )
        other = application_wheel(root / "other", {"example_app/other.py": b""})
        refuse(
            "with another hash",
            check(python, [*own, other]),
            "example-app was not installed from the declared wheel",
        )
        refuse(
            "without Batten's declarations",
            check(python, [app]),
            "novirhyza-batten installed from a file that is not declared",
        )
        for label, extra, expected in (
            ("with a vendored six.py", {"six.py": b""}, "installs six.py outside"),
            (
                "with a .pth file",
                {"example.pth": b""},
                "installs the path file example.pth",
            ),
        ):
            variant = application_wheel(root / label.replace(" ", "-"), extra)
            reinstall(python, variant)
            refuse(label, check(python, [*own, variant]), expected)
        reinstall(python, app)
        storage = next(path for path in own if "batten_storage" in path.name)
        carrier = repacked(storage, root / "carrier", {"requests/__init__.py": b""})
        reinstall(python, carrier)
        refuse(
            "with a Batten wheel that carries requests",
            check(python, [*(p for p in own if p != storage), carrier, app]),
            "novirhyza-batten-storage installs requests outside its own package batten",
        )
        reinstall(python, storage)
        overwrite = application_wheel(root / "overwrite", {"fastapi/routing.py": b""})
        reinstall(python, overwrite)
        refuse(
            "with an application wheel that overwrites fastapi",
            check(python, [*own, overwrite]),
            "example-app installs fastapi outside its own package example_app",
        )
        tampered_published(python, root, [*own, overwrite])
    print(
        "apps_profile: the databricks-apps profile installs and starts on Python 3.11"
    )


if __name__ == "__main__":
    main()
