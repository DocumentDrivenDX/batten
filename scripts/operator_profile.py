"""Install the `databricks-operator` profile as an operator does and run a table command
in it (ADR-025).

Builds Batten's wheels and a fabricated application wheel, prepares a deployment that
declares them, downloads the locked `umf-migration-runtime` release wheel, writes the
operator's hash-checked install file and installs it with pip into a fresh environment.
In that environment `python -P -m batten.hosting.databricks tables-prepare` must write a
migration, and `tables-migrate` must install it, with the released runtime, and grant the
batch role on a local PostgreSQL 18 that stands in for Lakebase. The operator profile's check must
refuse the environment once the application wheel is installed into it, and the App's
check (`databricks-apps`) must refuse the operator environment. Runs on the lock's
targets: Linux x86_64, Linux aarch64 or macOS arm64, with Python 3.11.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from apps_profile import application_wheel, declaration, refuse
from host_locks import OWN, ROOT, UMF_RUNTIME

PATHS = [ROOT / OWN["novirhyza-batten-local"] / "src", ROOT / "tests/lakebase"]

TARGETS = {("linux", "x86_64"), ("linux", "aarch64"), ("darwin", "arm64")}
CHECK = """
import json, sys
from batten.hosting.databricks import _declared, _deployment
wheels = tuple(_declared.Wheel(*item) for item in json.loads(sys.argv[1]))
_deployment.check_installed(wheels, None, sys.argv[2])
"""


def wheels_and_deployment(root: Path) -> tuple[Path, Path, str, list[Path]]:
    from batten.hosting.databricks._preparation import prepare
    from batten.hosting.databricks._relational import HOSTED, DataBinding
    from table_deployment import AUTHORIZATION, RESOURCE, bundle, roster, unseeded

    wheels = root / "source" / "wheels"
    for package in OWN.values():
        subprocess.run(
            ["uv", "build", "--wheel", str(ROOT / package), "--out-dir", str(wheels)],
            check=True,
        )
    (wheels / ".gitignore").unlink(missing_ok=True)
    application_wheel(wheels)
    folder = root / "source" / "deployment"
    folder.mkdir()
    archive = bundle(folder / "app.bab", AUTHORIZATION, unseeded())
    for name in ("app.js", "app.css"):
        (folder / name).write_text(f"/* fabricated {name} */")
    (folder / "identities.json").write_text(json.dumps(roster()))
    approval = prepare(
        archive,
        folder,
        folder / "identities.json",
        RESOURCE,
        data=DataBinding(HOSTED),
        wheels=wheels,
        source=root / "source",
        authors=["user:author@example.invalid"],
    )
    return archive, folder, approval, sorted(wheels.glob("*.whl"))


def operator_environment(root: Path, wheels: Path) -> Path:
    from batten.hosting.databricks._install import write_operator_install

    runtime = root / "runtime"
    runtime.mkdir()
    with urllib.request.urlopen(UMF_RUNTIME.url) as response:
        (runtime / UMF_RUNTIME.url.rsplit("/", 1)[1]).write_bytes(response.read())
    install = root / "operator-requirements.txt"
    write_operator_install(install, wheels)
    subprocess.run([sys.executable, "-m", "venv", str(root / "operator")], check=True)
    python = root / "operator" / "bin" / "python"
    subprocess.run(
        [str(python), "-m", "pip", "install", "--quiet", "--find-links", str(runtime)]
        + ["-r", str(install)],
        cwd=wheels.parent,
        check=True,
    )
    return python


def check(
    python: Path, wheels: list[Path], profile: str
) -> subprocess.CompletedProcess[str]:
    declared = json.dumps([declaration(path) for path in wheels])
    return subprocess.run(
        [str(python), "-P", "-c", CHECK, declared, profile],
        capture_output=True,
        text=True,
    )


def command(python: Path, environment: dict[str, str], *argv: str) -> dict[str, str]:
    done = subprocess.run(
        [str(python), "-P", "-m", "batten.hosting.databricks", *argv],
        capture_output=True,
        text=True,
        env={**os.environ, **environment},
    )
    if done.returncode != 0:
        sys.exit(f"operator_profile: {argv[0]} failed\n{done.stdout}{done.stderr}")
    found: dict[str, str] = json.loads(done.stdout.splitlines()[-1])
    return found


def tables(
    python: Path, root: Path, archive: Path, folder: Path, approval: str
) -> None:
    """tables-prepare, then tables-migrate --install and --grant-batch on a local
    PostgreSQL 18 that stands in for Lakebase."""
    from lakebase_fake import APP, cluster
    from table_deployment import CONFIGURATION, MEMBERSHIPS, PEOPLE, RESOURCE

    configuration, people = root / "configuration.json", root / "people.json"
    configuration.write_text(json.dumps(CONFIGURATION))
    people.write_text(json.dumps({"people": PEOPLE, "memberships": MEMBERSHIPS}))
    migration, binding = root / "migration.json", root / "binding.json"
    given = {
        "BATTEN_ENVIRONMENT_SHA256": approval,
        "BATTEN_POSTGRES_RESOURCE": RESOURCE,
    }
    release = [str(archive), str(folder)]
    pins = command(
        python,
        given,
        "tables-prepare",
        *release,
        f"--configuration={configuration}",
        f"--prepared-migration={migration}",
        f"--binding={binding}",
    )
    with cluster() as fake, fake.database() as name:
        given["BATTEN_PROVISION_DATABASE_URL"] = fake.provisioning_dsn(name)
        installed = command(
            python,
            given,
            "tables-migrate",
            *release,
            f"--login={APP}",
            "--install",
            f"--config={people}",
            f"--config-sha256={hashlib.sha256(people.read_bytes()).hexdigest()}",
            f"--prepared-migration={migration}",
            f"--binding={binding}",
            *(f"--{key}={value}" for key, value in pins.items()),
        )
        if "head" not in installed:
            sys.exit(f"operator_profile: tables-migrate --install said {installed}")
        command(
            python, given, "tables-migrate", *release, f"--login={APP}", "--grant-batch"
        )


def main() -> None:
    if (sys.platform, platform.machine()) not in TARGETS or sys.version_info[:2] != (
        3,
        11,
    ):
        sys.exit(
            "operator_profile: runs only on Linux x86_64 or aarch64, or macOS arm64, "
            "with Python 3.11"
        )
    sys.path += [str(path) for path in PATHS]
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        archive, folder, approval, built = wheels_and_deployment(root)
        python = operator_environment(root, root / "source" / "wheels")
        passed = check(python, built, "databricks-operator")
        if passed.returncode != 0:
            sys.exit(f"operator_profile: the operator check refused\n{passed.stderr}")
        refuse(
            "of the App on the operator environment",
            check(python, built, "databricks-apps"),
            "umf-migration-runtime 0.10.24 (locked absent)"
            if sys.platform == "linux"
            else "darwin-arm64-py3.11 is not a locked target",
        )
        tables(python, root, archive, folder, approval)
        app = next(path for path in built if path.name.startswith("example_app-"))
        subprocess.run(
            [str(python), "-m", "pip", "install", "--quiet", "--no-deps", str(app)],
            check=True,
        )
        refuse(
            "with the application wheel installed",
            check(python, built, "databricks-operator"),
            "example-app 1.0 (locked absent)",
        )
    print(
        "operator_profile: tables-prepare and tables-migrate ran in the databricks-operator "
        f"profile on {sys.platform}-{platform.machine()} with Python 3.11"
    )


if __name__ == "__main__":
    main()
