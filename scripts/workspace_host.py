"""Operator-run probes of the deployed Databricks host as real Apps on the dev workspace.

Accepts only the CLI profile `ashlar-dev` and creates only `batten-test-host-<id>` resources: a
Lakebase project, a secret scope (a fabricated ledger key and a fabricated probe value) and three
Apps. Apps `a` and `b` run the host (`batten.hosting.databricks.__main__`: the identity gate,
permission ledger, store family and realtime relay on Lakebase) with the Studio worker replaced
by a stand-in, plus probe routes (`probes/host_app`). App `c` is the permission approval app.

    uv run python scripts/workspace_host.py --state S up        # create everything, print names
    uv run python scripts/workspace_host.py --state S stage     # build the release, sync, deploy
    uv run python scripts/workspace_host.py --state S down      # delete everything it made

`up` writes the names to the state file so `down` can clean up after a failed run. Nothing it
produces is committed."""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

from workspace_stores import (
    ROOT,
    PREFIX,
    PROFILE,
    check_name,
    check_profile,
    databricks,
    user_name,
)

SCOPE_KEYS = ("ledger-hmac", "probe-value")
SUFFIXES = ("a", "b", "c")


@dataclass(frozen=True)
class HostNames:
    token: str

    @property
    def project(self) -> str:
        return f"{PREFIX}host-{self.token}"

    @property
    def scope(self) -> str:
        return f"{PREFIX}host-{self.token}"

    @property
    def apps(self) -> tuple[str, ...]:
        return tuple(f"{PREFIX}host-{self.token}-{s}" for s in SUFFIXES)

    @property
    def branch(self) -> str:
        return f"projects/{self.project}/branches/production"

    @property
    def endpoint(self) -> str:
        return f"{self.branch}/endpoints/primary"

    @property
    def folder(self) -> str:
        return f"{PREFIX}host-{self.token}"


def plan(names: HostNames) -> list[str]:
    return [
        f"Lakebase project  {names.project} (PostgreSQL 18, 300 s suspend)",
        f"secret scope      {names.scope} with fabricated ledger-hmac and probe-value",
        *(f"app               {app}" for app in names.apps),
        f"workspace folder  /Workspace/Users/<you>/{names.folder} (source of the Apps)",
    ]


def resources(names: HostNames, database: str) -> list[dict[str, object]]:
    scope = [
        {
            "name": key,
            "secret": {"scope": names.scope, "key": key, "permission": "READ"},
        }
        for key in SCOPE_KEYS
    ]
    postgres = {
        "name": "postgres",
        "postgres": {
            "branch": names.branch,
            "database": database,
            "permission": "CAN_CONNECT_AND_CREATE",
        },
    }
    return [*scope, postgres]


def database_name(profile: str, names: HostNames) -> str:
    """The resource name of the branch's default database (`databricks_postgres`)."""
    listing = json.loads(databricks(profile, "postgres", "list-databases", names.branch))
    for item in listing:
        if item["name"].endswith("/databases/databricks-postgres"):
            return str(item["name"])
    return str(listing[0]["name"])


def create(profile: str, names: HostNames) -> None:
    body = {
        "spec": {
            "display_name": check_name(names.project),
            "pg_version": 18,
            "default_endpoint_settings": {"suspend_timeout_duration": "300s"},
        }
    }
    databricks(profile, "postgres", "create-project", names.project, "--json", json.dumps(body))
    databricks(profile, "secrets", "create-scope", check_name(names.scope))
    values = {
        "ledger-hmac": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("="),
        "probe-value": "fabricated-" + secrets.token_hex(8),
    }
    for key, value in values.items():
        databricks(profile, "secrets", "put-secret", names.scope, key, "--string-value", value)
    database = database_name(profile, names)
    for app in names.apps:
        body = {"name": check_name(app), "resources": resources(names, database)}
        databricks(
            profile, "apps", "create", "--no-compute", "--no-wait", "--json", json.dumps(body)
        )


def cleanup(profile: str, names: HostNames) -> list[str]:
    for app in names.apps:
        databricks(profile, "apps", "delete", check_name(app), check=False)
    databricks(profile, "secrets", "delete-scope", check_name(names.scope), check=False)
    databricks(profile, "postgres", "delete-project", f"projects/{check_name(names.project)}", check=False)
    folder = f"/Workspace/Users/{user_name(profile)}/{check_name(names.folder)}"
    databricks(profile, "workspace", "delete", folder, "--recursive", check=False)
    left: list[str] = []
    for _ in range(12):  # deletion is asynchronous
        listing = " ".join(
            databricks(profile, *command, check=False)
            for command in (
                ("apps", "list"),
                ("secrets", "list-scopes"),
                ("postgres", "list-projects"),
            )
        )
        left = [n for n in (names.project, names.scope, *names.apps) if n in listing]
        if not left:
            break
        time.sleep(10)
    return left


SCHEMA = "batten_host"
COMPONENTS = ["permissions", "realtime", "notify"]
FIND_LINKS = "https://github.com/DocumentDrivenDX/pgserver/releases/expanded_assets/pg18.6-pgv0.8.6-r2"
LOCAL_VERSION = "0.1.0a3"
PINNED = (
    "umf-core", "umf-access", "umf-codegen", "umf-weft", "psycopg", "psycopg-pool", "pgserver-pg18",
    "starlette", "uvicorn", "opentelemetry-sdk", "databricks-sdk",
)
CHANNELS = {"realtime": {"channels": [
    {"id": "invoices", "payload": "invoice-event"},
    {"id": "inbox", "payload": "notice", "scope": "user"},
]}}
STORES = {
    "schema": SCHEMA, "components": COMPONENTS, "sharesApplicationData": True,
    "realtime": {"audiences": {"invoices": "everyone"}},
}


def restamp(wheel: Path, stamp: str) -> Path:
    """The same wheel under a new version. An App keeps its virtual environment between
    deployments and pip does not reinstall a local wheel of the version already installed."""
    target = wheel.with_name(wheel.name.replace(LOCAL_VERSION, stamp))
    with zipfile.ZipFile(wheel) as old, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new:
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
        "id": "example.app", "umf": "0.10.0",
        "modules": [{"extensions": {"umf.actions": {"actions": [
            {"id": op, "authorization": {"kind": "roles", "profile": "p", "roles": [role]}}
            for op, role in (("read", "member"), ("write", "admin"))
        ]}}}],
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


def workspace(profile: str) -> tuple[str, str, str]:
    """The operator's email and SCIM id, and the workspace id (the proxy forwards `id@workspace`)."""
    me = json.loads(databricks(profile, "current-user", "me"))
    env = json.loads(databricks(profile, "auth", "env"))["env"]
    found = re.search(r"adb-(\d+)", env["DATABRICKS_HOST"])
    assert found is not None
    return str(me["userName"]).lower(), str(me["id"]), found.group(1)


def app_info(profile: str, app: str) -> dict[str, str]:
    info = json.loads(databricks(profile, "apps", "get", app))
    return {"url": info["url"], "client_id": info["service_principal_client_id"]}


def build(profile: str, names: HostNames, root: Path) -> None:
    """Wheels, the pinned release and one source folder per App under `root`."""
    from batten.hosting.databricks import _deployment
    from batten.hosting.databricks._relational import data_binding
    from prepare_databricks_app import prepare

    email, scim, workspace_id = workspace(profile)
    person = f"{scim}@{workspace_id}"
    wheels = root / "wheels"
    for package in ("batten", "batten-storage", "batten-local"):
        subprocess.run(
            ["uv", "build", "--wheel", str(ROOT / "packages" / package), "--out-dir", str(wheels)],
            check=True, capture_output=True,
        )
    (wheels / ".gitignore").unlink()
    stamp = f"{LOCAL_VERSION}.post{int(time.time())}"
    for built in sorted(wheels.glob("*.whl")):
        restamp(built, stamp)
    lines = [f"--find-links {FIND_LINKS}"]
    lines += [f"./wheels/{w.name}" for w in sorted(wheels.glob("*.whl"))]
    lines += ["psycopg[binary]==" + version("psycopg")]
    lines += [f"{n}=={version(n)}" for n in PINNED if n != "psycopg"]
    endpoint = json.loads(databricks(profile, "postgres", "get-endpoint", names.endpoint))
    host = endpoint["status"]["hosts"]["host"]
    folder = root / "stage"
    folder.mkdir(parents=True)
    release(folder)
    (folder / "identities.json").write_text(json.dumps({
        "identityBindings": [{"principal": f"user:{email}", "subject": person, "key": "business-key"}],
        "roles": [{"role": "member", "principals": [f"user:{email}"]}, {"role": "admin", "principals": []}],
    }))
    (folder / "capabilities.json").write_text(json.dumps({"stores": STORES, **CHANNELS}))
    data = {"provider": "batten.lakebase.prepared-worker", "settings": {
        "endpoint": names.endpoint, "host": host, "database": "databricks_postgres"}}
    (folder / "data.json").write_text(json.dumps(data))
    versions = {n: stamp for n in ("novirhyza-batten", "novirhyza-batten-storage", "novirhyza-batten-local")}
    original = _deployment.version
    _deployment.version = lambda name: versions.get(name) or original(name)
    resource = f"postgres:{names.project}/ledger"
    digest = prepare(
        folder / "app.bab", folder / "deployment", folder / "identities.json", resource,
        None, folder / "capabilities.json",
        data_binding(data["provider"], data["settings"]),
    )
    approvers = json.dumps({"approvers": {f"user:{email}": {"id": person, "roles": ["operator"]}}})
    for app, mode in zip(names.apps, ("headers", "token", "headers")):
        target = root / app[-1]
        shutil.copytree(wheels, target / "wheels")
        (target / "requirements.txt").write_text("\n".join(lines) + "\n")
        origin = app_info(profile, app)["url"].rstrip("/")
        env = {
            "BATTEN_LEDGER_KEY": ("valueFrom", "ledger-hmac"),
            "BATTEN_APP_ORIGIN": ("value", origin),
            "BATTEN_AUDIT_DIRECTORY": ("value", "/tmp/batten-audit"),
            "BATTEN_IDENTITY_VERIFICATION": ("value", mode),
            "BATTEN_LAKEBASE_CA_FILE": ("value", "/etc/ssl/certs/ca-certificates.crt"),
            # The Apps runtime injects PGHOST, PGDATABASE and PGUSER for a database resource, not this.
            "ENDPOINT_NAME": ("value", names.endpoint),
        }
        if app.endswith("c"):
            (target / "approvers.json").write_text(approvers)
            env |= {
                "BATTEN_STORE_SCHEMA": ("value", SCHEMA),
                "BATTEN_APPROVERS_FILE": ("value", "approvers.json"),
                "BATTEN_APPROVERS_SHA256": ("value", hashlib.sha256(approvers.encode()).hexdigest()),
            }
            command = ["python", "app.py"]
            shutil.copy(ROOT / "scripts/probes/host_app/approval.py.template", target / "app.py")
        else:
            shutil.copytree(folder / "deployment", target / "deployment")
            shutil.copy(folder / "app.bab", target / "app.bab")
            env |= {
                "BATTEN_PROBE_VALUE": ("valueFrom", "probe-value"),
                "BATTEN_SECRET_SCOPE": ("value", names.scope),
                "BATTEN_ENVIRONMENT_SHA256": ("value", digest),
                "BATTEN_POSTGRES_RESOURCE": ("value", resource),
                "BATTEN_MANIFEST_AUTHORS": ("value", "user:author@example.invalid"),
            }
            command = ["python", "app.py", "app.bab", "deployment"]
            shutil.copy(ROOT / "scripts/probes/host_app/app.py.template", target / "app.py")
        (target / "app.yaml").write_text(
            "command: " + json.dumps(command) + "\nenv:\n" + "".join(
                f"  - name: {k}\n    {kind}: {json.dumps(v)}\n" for k, (kind, v) in env.items())
        )
    job = root / "job"
    job.mkdir()
    shutil.copy(ROOT / "scripts/probes/host_app/host_job.py", job / "host_job.py")
    # `pgserver-pg18` is a GitHub release wheel the job cannot resolve, so the job imports
    # `batten-local` from source and a stub where `batten.umf_postgres.local` imports pgserver.
    shutil.copytree(ROOT / "packages/batten-local/src", job / "local", ignore=shutil.ignore_patterns("__pycache__"))
    (job / "stubs" / "pgserver").mkdir(parents=True)
    (job / "stubs" / "pgserver" / "__init__.py").write_text("")
    (job / "stubs" / "pgserver" / "postgres_server.py").write_text("def get_server(*a, **k):\n    raise RuntimeError('no server')\n")
    print("environment sha256", digest)


def remote(profile: str, names: HostNames) -> str:
    return f"/Workspace/Users/{user_name(profile)}/{names.folder}"


def sync(profile: str, names: HostNames, root: Path) -> None:
    path = remote(profile, names)
    databricks(profile, "workspace", "mkdirs", path)
    for old in ("wheels", *(f for f in SUFFIXES), "job"):  # a stale wheel would be installed too
        databricks(profile, "workspace", "delete", f"{path}/{old}", "--recursive", check=False)
    databricks(profile, "workspace", "import-dir", str(root), path, "--overwrite")


def deploy(profile: str, names: HostNames, app: str) -> str:
    databricks(profile, "apps", "start", app, check=False)
    try:
        databricks(profile, "apps", "deploy", app, "--source-code-path", f"{remote(profile, names)}/{app[-1]}")
    except RuntimeError as error:
        return f"deploy failed: {error}"
    return "deployed"


def logs(profile: str, app: str, lines: int = 60) -> str:
    done = subprocess.run(
        ["databricks", "--profile", profile, "apps", "logs", app, "--tail-lines", str(lines)],
        capture_output=True, text=True,
    )
    return done.stdout + done.stderr


def run_job(profile: str, names: HostNames, steps: list[dict[str, object]]) -> int:
    """One serverless run as the operator (the Lakebase endpoint resolves only in the workspace)."""
    base = remote(profile, names)
    endpoint = json.loads(databricks(profile, "postgres", "get-endpoint", names.endpoint))
    task = {
        "scope": names.scope, "host": endpoint["status"]["hosts"]["host"], "database": "databricks_postgres",
        "endpoint": names.endpoint, "user": workspace(profile)[0], "schema": SCHEMA,
        "components": COMPONENTS, "logins": [workspace(profile)[0], *(app_info(profile, a)["client_id"] for a in names.apps)],
        "steps": steps,
    }
    with tempfile.TemporaryDirectory() as scratch:
        (Path(scratch) / "task.json").write_text(json.dumps(task))
        databricks(profile, "workspace", "import", f"{base}/job/task.json", "--file", str(Path(scratch) / "task.json"),
                   "--format", "RAW", "--overwrite")
    listing = json.loads(databricks(profile, "workspace", "list", f"{base}/wheels"))
    dependencies = [i["path"] for i in listing if i["path"].endswith(".whl") and "local" not in i["path"]] + [
        "psycopg[binary]", "psycopg-pool", "databricks-sdk>=0.81.0", "umf-access>=0.10.15,<0.11",
        "umf-codegen>=0.10.15,<0.11", "umf-weft>=0.4.57,<0.5", "starlette>=1.10,<2", "uvicorn>=0.54,<1",
        "opentelemetry-sdk>=1.45,<2",
    ]
    body = {
        "run_name": f"{names.folder}-{int(time.time())}",
        "tasks": [{
            "task_key": "ops", "environment_key": "ops",
            "spark_python_task": {"python_file": f"{base}/job/host_job.py", "parameters": [f"{base}/job/task.json"]},
        }],
        "environments": [{"environment_key": "ops", "spec": {"environment_version": "3", "dependencies": dependencies}}],
    }
    databricks(profile, "jobs", "submit", "--json", json.dumps(body), check=False)
    runs = json.loads(databricks(profile, "jobs", "list-runs", "--limit", "5"))
    listed = next(r for r in runs if r.get("run_name") == body["run_name"])
    run = json.loads(databricks(profile, "jobs", "get-run", str(listed["run_id"])))
    out = json.loads(databricks(profile, "jobs", "get-run-output", str(run["tasks"][0]["run_id"]), check=False) or "{}")
    print(out.get("logs") or out.get("error") or json.dumps(out)[:2000])
    print(out.get("error_trace", "")[:3000])
    return 0 if run["state"].get("result_state") == "SUCCESS" else 1


def call(profile: str, url: str, path: str, method: str = "GET", body: object | None = None,
         headers: dict[str, str] | None = None) -> tuple[int, str]:
    token = json.loads(databricks(profile, "auth", "token"))["access_token"]
    request = urllib.request.Request(
        url.rstrip("/") + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, response.read(1_000_000).decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read(2000).decode()


def watch(profile: str, url: str, path: str, seconds: float) -> None:
    """Read an event stream and print when each line arrives, relative to the request."""
    token = json.loads(databricks(profile, "auth", "token"))["access_token"]
    parts = urlsplit(url)
    started = time.monotonic()
    conn = http.client.HTTPSConnection(parts.netloc, timeout=seconds + 60)
    conn.request("GET", path, headers={"Authorization": f"Bearer {token}", "Accept": "text/event-stream"})
    response = conn.getresponse()
    print(f"{time.monotonic() - started:7.1f}s status {response.status} {response.getheader('content-type')}", flush=True)
    try:
        while True:
            line = response.readline()
            if not line:
                print(f"{time.monotonic() - started:7.1f}s stream ended by the server", flush=True)
                return
            text = line.decode().rstrip()
            if text:
                print(f"{time.monotonic() - started:7.1f}s {text[:100]}", flush=True)
    except Exception as error:
        print(f"{time.monotonic() - started:7.1f}s {type(error).__name__}: {str(error)[:100]}", flush=True)


def named(names: HostNames, letter: str) -> str:
    return f"{names.folder}-{letter}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=PROFILE)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--root", type=Path, help="the staging folder (outside the checkout)")
    parser.add_argument("command", choices=("plan", "up", "stage", "deploy", "job", "call", "watch", "logs", "down"))
    parser.add_argument("rest", nargs="*")
    args = parser.parse_args()
    profile = check_profile(args.profile)
    if args.command == "plan":
        print("\n".join(plan(HostNames(secrets.token_hex(3)))))
        return 0
    if args.command == "up":
        names = HostNames(secrets.token_hex(3))
        args.state.write_text(json.dumps(asdict(names)))  # first, so a failure can be cleaned up
        create(profile, names)
        print("\n".join(plan(names)))
        return 0
    names = HostNames(**json.loads(args.state.read_text()))
    match args.command:
        case "stage":
            assert args.root is not None
            build(profile, names, args.root)
            sync(profile, names, args.root)
        case "deploy":
            for letter in args.rest:
                print(named(names, letter), deploy(profile, names, named(names, letter)))
        case "logs":
            print(logs(profile, named(names, args.rest[0]), int(args.rest[1]) if len(args.rest) > 1 else 60))
        case "job":
            return run_job(profile, names, json.loads(args.rest[0]))
        case "call":  # LETTER PATH [METHOD [JSON BODY [HEADER=VALUE ...]]]
            letter, path, *more = args.rest
            body = json.loads(more[1]) if len(more) > 1 else None
            extra = dict(item.split("=", 1) for item in more[2:])
            status, text = call(profile, app_info(profile, named(names, letter))["url"], path, more[0] if more else "GET", body, extra)
            print(status, text)
        case "watch":  # LETTER PATH SECONDS
            watch(profile, app_info(profile, named(names, args.rest[0]))["url"], args.rest[1], float(args.rest[2]))
        case _:
            left = cleanup(profile, names)
            print("left behind:", ", ".join(left) if left else "nothing")
            return 1 if left else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
