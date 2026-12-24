"""Install the `databricks-apps` profile as an App does and run the host's start check (ADR-024).

Builds Batten's wheels and a fabricated application wheel, writes the hash-checked install
file, installs it with pip into a fresh environment, and runs the start check under
`python -P`. It passes with the wheel declared, and is refused without the declaration and
with another hash. Runs only on the lock's target, Linux x86_64 with Python 3.11.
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

APP = ("example-app", "example_app", "1.0")
CHECK = """
import sys
from batten.hosting.databricks import _deployment, _lock
name, version, sha256 = sys.argv[1:4]
_deployment.check_installed(_lock.Wheel(name, version, sha256) if name else None)
"""


def record_line(name: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return f"{name},sha256={digest.decode()},{len(data)}"


def application_wheel(directory: Path) -> Path:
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
    }
    record = [record_line(path, data) for path, data in files.items()]
    files[f"{info}/RECORD"] = ("\n".join([*record, f"{info}/RECORD,,"]) + "\n").encode()
    path = directory / f"{module}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for item, data in files.items():
            archive.writestr(zipfile.ZipInfo(item, (2026, 1, 1, 0, 0, 0)), data)
    return path


def check(python: Path, *declared: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(python), "-P", "-c", CHECK, *(declared or ("", "", ""))],
        capture_output=True,
        text=True,
    )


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
        sha256 = hashlib.sha256(application_wheel(wheels).read_bytes()).hexdigest()
        (root / "requirements.txt").write_text(install_file(lock, wheels))
        subprocess.run([sys.executable, "-m", "venv", str(root / "app")], check=True)
        python = root / "app" / "bin" / "python"
        subprocess.run(
            [str(python), "-m", "pip", "install", "--quiet", "-r", "requirements.txt"],
            cwd=root,
            check=True,
        )
        name, _, version = APP
        passed = check(python, name, version, sha256)
        undeclared = check(python)
        moved = check(python, name, version, "0" * 64)
    if passed.returncode != 0:
        sys.exit(
            f"apps_profile: the start check refused the declared wheel\n{passed.stderr}"
        )
    for label, result, expected in (
        ("without the declaration", undeclared, f"{name} {version} (locked absent)"),
        (
            "with another hash",
            moved,
            f"{name} was not installed from the declared wheel",
        ),
    ):
        if result.returncode == 0 or expected not in result.stderr:
            sys.exit(
                f"apps_profile: the start check {label} did not refuse\n{result.stderr}"
            )
    print(
        "apps_profile: the databricks-apps profile installs and starts on Python 3.11"
    )


if __name__ == "__main__":
    main()
