"""Build the release, wheels and per-App source folders for the host probes."""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

from host_locks import OWN
from workspace_host_names import COMPONENTS, SCHEMA, HostNames, app_info, workspace
from workspace_stores import ROOT, databricks

LOCAL_VERSION = "0.1.0a5"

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
    """The same wheel under a new version, with a `RECORD` that matches it. An App keeps its
    virtual environment between deployments and pip does not reinstall a local wheel of the
    version already installed."""
    target = wheel.with_name(wheel.name.replace(LOCAL_VERSION, stamp))
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(wheel) as old:
        for item in old.infolist():
            data = old.read(item)
            if ".dist-info/" in item.filename:
                data = data.replace(LOCAL_VERSION.encode(), stamp.encode())
            files[item.filename.replace(LOCAL_VERSION, stamp)] = data
    record = next(name for name in files if name.endswith(".dist-info/RECORD"))
    lines = [
        f"{name},sha256={digest(data)},{len(data)}"
        for name, data in files.items()
        if name != record
    ]
    files[record] = ("\n".join([*lines, f"{record},,"]) + "\n").encode()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new:
        for name, data in files.items():
            new.writestr(name, data)
    wheel.unlink()
    return target


def digest(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")


NOTE_ID = {"module": "notes", "element": "note_id"}
PHYSICAL = {
    "umf": "0.10.0",
    "id": "example.notes",
    "title": "Fabricated notes",
    "vocabularies": {"umf.tables": {"version": "0.1.0"}},
    "modules": [
        {
            "id": "notes",
            "namespace": "example.notes",
            "elements": [
                {
                    "id": "note_id",
                    "name": "note_id",
                    "kind": "field",
                    "scalarType": "string",
                    "cardinality": "one",
                    "nullability": "required",
                    "extensions": {},
                },
                {
                    "id": "note",
                    "name": "note",
                    "kind": "record",
                    "members": [NOTE_ID],
                    "keys": [
                        {
                            "id": "primary",
                            "name": "primary",
                            "primary": True,
                            "fields": [NOTE_ID],
                        }
                    ],
                    "extensions": {},
                },
            ],
            "extensions": {
                "umf.tables": {
                    "profile": "postgresql18/0.1",
                    "tables": [
                        {
                            "id": "notes",
                            "record": {"module": "notes", "element": "note"},
                            "name": "notes",
                            "columns": [
                                {
                                    "field": NOTE_ID,
                                    "name": "id",
                                    "nativeType": {"kind": "text"},
                                }
                            ],
                            "indexes": [],
                            "checks": [],
                            "foreignKeys": [],
                            "policy": {
                                "mode": "native-rls",
                                "person": {
                                    c: {"kind": "allow" if c == "select" else "deny"}
                                    for c in ("select", "insert", "update", "delete")
                                },
                                "batch": {
                                    c: {"kind": "deny"}
                                    for c in ("select", "insert", "update", "delete")
                                },
                            },
                        }
                    ],
                    "seedSets": [],
                    "commands": [],
                }
            },
        }
    ],
}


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
        "physical": PHYSICAL,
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


def build_wheels(root: Path) -> tuple[Path, str]:
    """Batten's own wheels under one fresh version. The wheels folder must hold no wheel yet: a
    stale one would be restamped and installed too."""
    wheels = root / "wheels"
    if wheels.is_dir() and any(wheels.glob("*.whl")):
        raise SystemExit(f"refused: {wheels} already holds wheels")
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
            capture_output=True,
        )
    (wheels / ".gitignore").unlink()
    stamp = f"{LOCAL_VERSION}.post{int(time.time())}"
    for built in sorted(wheels.glob("*.whl")):
        restamp(built, stamp)
    return wheels, stamp


def pinned_release(profile: str, names: HostNames, folder: Path, resource: str) -> str:
    """Prepare the deployment documents for the fabricated release; returns the environment
    digest."""
    email, scim, workspace_id = workspace(profile)
    endpoint = json.loads(
        databricks(profile, "postgres", "get-endpoint", names.endpoint)
    )
    person = Person(email, f"{scim}@{workspace_id}")
    return prepared_release(
        folder, person, names.endpoint, endpoint["status"]["hosts"]["host"], resource
    )


@dataclass(frozen=True)
class Person:
    email: str
    subject: str


def prepared_release(
    folder: Path, person: Person, endpoint: str, host: str, resource: str
) -> str:
    """The fabricated release prepared against Batten's wheels in `folder / "wheels"`, with
    nothing read from a workspace."""
    from batten.hosting.databricks._preparation import prepare
    from batten.hosting.databricks._relational import data_binding

    release(folder)
    (folder / "identities.json").write_text(
        json.dumps({
            "identityBindings": [
                {
                    "principal": f"user:{person.email}",
                    "subject": person.subject,
                    "key": "business-key",
                }
            ],
            "roles": [
                {"role": "member", "principals": [f"user:{person.email}"]},
                {"role": "admin", "principals": []},
            ],
        })
    )
    (folder / "capabilities.json").write_text(
        json.dumps({"stores": STORES, **CHANNELS})
    )
    settings = {"endpoint": endpoint, "host": host, "database": "databricks_postgres"}
    return prepare(
        folder / "app.bab",
        folder / "deployment",
        folder / "identities.json",
        resource,
        None,
        folder / "capabilities.json",
        data_binding("batten.lakebase.prepared-worker", settings),
        wheels=folder / "wheels",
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
    digest: str,
) -> None:
    """One App's source: wheels, requirements, entry point, pinned release (hosts) or approvers."""
    target = root / app[-1]
    shutil.copytree(root / "wheels", target / "wheels")
    shutil.copy(root / "stage" / "requirements.txt", target / "requirements.txt")
    template = ROOT / "scripts/probes/host_app"
    env = {
        "BATTEN_LEDGER_KEY": ("valueFrom", "ledger-hmac"),
        "BATTEN_APP_ORIGIN": ("value", app_info(profile, app)["url"].rstrip("/")),
        "BATTEN_AUDIT_DIRECTORY": ("value", "/tmp/batten-audit"),
        "BATTEN_IDENTITY_VERIFICATION": ("value", mode),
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
        command = ["python", "-P", "app.py"]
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
        command = ["python", "-P", "app.py", "app.bab", "deployment"]
        shutil.copy(template / "app.py.template", target / "app.py")
    (target / "app.yaml").write_text(app_yaml(command, env))


def job_folder(root: Path) -> None:
    """The operator job's entry point; its environment installs Batten's own wheels."""
    (root / "job").mkdir()
    shutil.copy(
        ROOT / "scripts/probes/host_app/host_job.py.template",
        root / "job" / "host_job.py",
    )


def build(profile: str, names: HostNames, root: Path) -> None:
    """Wheels, the pinned release and one source folder per App under `root`."""
    wheels, _ = build_wheels(root)
    (root / "stage").mkdir()
    shutil.copytree(wheels, root / "stage" / "wheels")
    digest = pinned_release(
        profile, names, root / "stage", f"postgres:{names.project}/ledger"
    )
    for app, mode in zip(names.apps, ("headers", "token", "headers"), strict=True):
        app_folder(profile, names, root, app, mode, digest)
    job_folder(root)
    print("environment sha256", digest)
