"""Build the release, wheels and per-App source folders for the host probes."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
import zipfile
from importlib.metadata import version
from pathlib import Path

from workspace_host_names import COMPONENTS, SCHEMA, HostNames, app_info, workspace
from workspace_stores import ROOT, databricks

FIND_LINKS = "https://github.com/DocumentDrivenDX/pgserver/releases/expanded_assets/pg18.6-pgv0.8.6-r2"

LOCAL_VERSION = "0.1.0a3"

PINNED = (
    "umf-core",
    "umf-access",
    "umf-codegen",
    "umf-weft",
    "psycopg",
    "psycopg-pool",
    "pgserver-pg18",
    "starlette",
    "uvicorn",
    "opentelemetry-sdk",
    "databricks-sdk",
)

CHANNELS = {
    "realtime": {
        "channels": [
            {"id": "invoices", "payload": "invoice-event"},
            {"id": "inbox", "payload": "notice", "scope": "user"},
        ]
    }
}

STORES = {
    "schema": SCHEMA,
    "components": COMPONENTS,
    "sharesApplicationData": True,
    "realtime": {"audiences": {"invoices": "everyone"}},
}


def restamp(wheel: Path, stamp: str) -> Path:
    """The same wheel under a new version. An App keeps its virtual environment between
    deployments and pip does not reinstall a local wheel of the version already installed."""
    target = wheel.with_name(wheel.name.replace(LOCAL_VERSION, stamp))
    with (
        zipfile.ZipFile(wheel) as old,
        zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new,
    ):
        for item in old.infolist():
            data = old.read(item)
            if ".dist-info/" in item.filename:
                data = data.replace(LOCAL_VERSION.encode(), stamp.encode())
            new.writestr(item.filename.replace(LOCAL_VERSION, stamp), data)
    wheel.unlink()
    return target


def release(folder: Path) -> Path:
    """A fabricated two-operation release: `read` for members, `write` for admins."""
    from batten.hosting.databricks._deployment import pin

    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [
            {
                "extensions": {
                    "umf.actions": {
                        "actions": [
                            {
                                "id": op,
                                "authorization": {
                                    "kind": "roles",
                                    "profile": "p",
                                    "roles": [role],
                                },
                            }
                            for op, role in (("read", "member"), ("write", "admin"))
                        ]
                    }
                }
            }
        ],
        "extensions": {"umf.app": {"roles": [{"id": "member"}, {"id": "admin"}]}},
    }).encode()
    prepared = json.dumps({
        "format": "umf.app.local-postgres/1",
        "sourceSha256": pin("example.app", source)["sha256"],
        "operations": ["read", "write"],
    }).encode()
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {**pin("example.app", source), "path": "application.umf.json"},
        "prepared": {
            "prepared.json": pin("prepared.json", prepared)["sha256"],
            "worker.mjs": pin("worker.mjs", b"stand-in worker")["sha256"],
        },
    })
    archive = folder / "app.bab"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", manifest)
        bundle.writestr("application.umf.json", source)
        bundle.writestr("prepared.json", prepared)
        bundle.writestr("worker.mjs", b"stand-in worker")
    deployment = folder / "deployment"
    deployment.mkdir()
    for name in ("worker.mjs", "app.js", "app.css"):
        (deployment / name).write_bytes(f"stand-in {name}".encode())
    return archive


def build_wheels(root: Path) -> tuple[Path, str, list[str]]:
    """The three wheels under one fresh version, and the lines of `requirements.txt`."""
    wheels = root / "wheels"
    for package in ("batten", "batten-storage", "batten-local"):
        subprocess.run(
            [
                "uv",
                "build",
                "--wheel",
                str(ROOT / "packages" / package),
                "--out-dir",
                str(wheels),
            ],
            check=True,
            capture_output=True,
        )
    (wheels / ".gitignore").unlink()
    stamp = f"{LOCAL_VERSION}.post{int(time.time())}"
    for built in sorted(wheels.glob("*.whl")):
        restamp(built, stamp)
    lines = [f"--find-links {FIND_LINKS}"]
    lines += [f"./wheels/{w.name}" for w in sorted(wheels.glob("*.whl"))]
    lines += ["psycopg[binary]==" + version("psycopg")]
    lines += [f"{n}=={version(n)}" for n in PINNED if n != "psycopg"]
    return wheels, stamp, lines


def pinned_release(
    profile: str, names: HostNames, folder: Path, stamp: str, resource: str
) -> str:
    """Prepare the deployment documents for the fabricated release; returns the environment digest."""
    from batten.hosting.databricks import _deployment
    from batten.hosting.databricks._relational import data_binding
    from prepare_databricks_app import prepare

    email, scim, workspace_id = workspace(profile)
    endpoint = json.loads(
        databricks(profile, "postgres", "get-endpoint", names.endpoint)
    )
    release(folder)
    (folder / "identities.json").write_text(
        json.dumps({
            "identityBindings": [
                {
                    "principal": f"user:{email}",
                    "subject": f"{scim}@{workspace_id}",
                    "key": "business-key",
                }
            ],
            "roles": [
                {"role": "member", "principals": [f"user:{email}"]},
                {"role": "admin", "principals": []},
            ],
        })
    )
    (folder / "capabilities.json").write_text(
        json.dumps({"stores": STORES, **CHANNELS})
    )
    settings = {
        "endpoint": names.endpoint,
        "host": endpoint["status"]["hosts"]["host"],
        "database": "databricks_postgres",
    }
    # This checkout does not install batten-local; the App installs these exact versions.
    ours = ("novirhyza-batten", "novirhyza-batten-storage", "novirhyza-batten-local")
    original = _deployment.version

    def installed(distribution_name: str) -> str:
        return stamp if distribution_name in ours else original(distribution_name)

    setattr(_deployment, "version", installed)
    return prepare(
        folder / "app.bab",
        folder / "deployment",
        folder / "identities.json",
        resource,
        None,
        folder / "capabilities.json",
        data_binding("batten.lakebase.prepared-worker", settings),
    )


def app_yaml(command: list[str], env: dict[str, tuple[str, str]]) -> str:
    body = "".join(
        f"  - name: {k}\n    {kind}: {json.dumps(v)}\n" for k, (kind, v) in env.items()
    )
    return f"command: {json.dumps(command)}\nenv:\n{body}"


def app_folder(
    profile: str,
    names: HostNames,
    root: Path,
    app: str,
    mode: str,
    requirements: list[str],
    digest: str,
) -> None:
    """One App's source: wheels, requirements, entry point, pinned release (hosts) or approvers."""
    target = root / app[-1]
    shutil.copytree(root / "wheels", target / "wheels")
    (target / "requirements.txt").write_text("\n".join(requirements) + "\n")
    template = ROOT / "scripts/probes/host_app"
    env = {
        "BATTEN_LEDGER_KEY": ("valueFrom", "ledger-hmac"),
        "BATTEN_APP_ORIGIN": ("value", app_info(profile, app)["url"].rstrip("/")),
        "BATTEN_AUDIT_DIRECTORY": ("value", "/tmp/batten-audit"),
        "BATTEN_IDENTITY_VERIFICATION": ("value", mode),
        "BATTEN_LAKEBASE_CA_FILE": ("value", "/etc/ssl/certs/ca-certificates.crt"),
        # The Apps runtime injects PGHOST, PGDATABASE and PGUSER for a database resource, not this.
        "ENDPOINT_NAME": ("value", names.endpoint),
    }
    if app.endswith("c"):
        email, scim, workspace_id = workspace(profile)
        approvers = json.dumps({
            "approvers": {
                f"user:{email}": {"id": f"{scim}@{workspace_id}", "roles": ["operator"]}
            }
        })
        (target / "approvers.json").write_text(approvers)
        env |= {
            "BATTEN_STORE_SCHEMA": ("value", SCHEMA),
            "BATTEN_APPROVERS_FILE": ("value", "approvers.json"),
            "BATTEN_APPROVERS_SHA256": (
                "value",
                hashlib.sha256(approvers.encode()).hexdigest(),
            ),
        }
        command = ["python", "app.py"]
        shutil.copy(template / "approval.py.template", target / "app.py")
    else:
        shutil.copytree(root / "stage" / "deployment", target / "deployment")
        shutil.copy(root / "stage" / "app.bab", target / "app.bab")
        env |= {
            "BATTEN_PROBE_VALUE": ("valueFrom", "probe-value"),
            "BATTEN_SECRET_SCOPE": ("value", names.scope),
            "BATTEN_ENVIRONMENT_SHA256": ("value", digest),
            "BATTEN_POSTGRES_RESOURCE": ("value", f"postgres:{names.project}/ledger"),
            "BATTEN_MANIFEST_AUTHORS": ("value", "user:author@example.invalid"),
        }
        command = ["python", "app.py", "app.bab", "deployment"]
        shutil.copy(template / "app.py.template", target / "app.py")
    (target / "app.yaml").write_text(app_yaml(command, env))


def job_folder(root: Path) -> None:
    """The operator job's files. `pgserver-pg18` is a GitHub release wheel the job cannot
    resolve, so the job imports `batten-local` from source and a stub where
    `batten.umf_postgres.local` imports pgserver."""
    job = root / "job"
    job.mkdir()
    shutil.copy(
        ROOT / "scripts/probes/host_app/host_job.py.template", job / "host_job.py"
    )
    shutil.copytree(
        ROOT / "packages/batten-local/src",
        job / "local",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    stub = job / "stubs" / "pgserver"
    stub.mkdir(parents=True)
    (stub / "__init__.py").write_text("")
    (stub / "postgres_server.py").write_text(
        "def get_server(*a, **k):\n    raise RuntimeError('no server')\n"
    )


def build(profile: str, names: HostNames, root: Path) -> None:
    """Wheels, the pinned release and one source folder per App under `root`."""
    _, stamp, requirements = build_wheels(root)
    (root / "stage").mkdir()
    digest = pinned_release(
        profile, names, root / "stage", stamp, f"postgres:{names.project}/ledger"
    )
    for app, mode in zip(names.apps, ("headers", "token", "headers"), strict=True):
        app_folder(profile, names, root, app, mode, requirements, digest)
    job_folder(root)
    print("environment sha256", digest)
