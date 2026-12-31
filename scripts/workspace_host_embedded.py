"""The embedded application's declared job on the dev workspace (`workspace_host.py embedded-job`).

`stage_job` builds, under `ROOT/job-release`, Batten's wheels and the fabricated application's
wheel (`probes/job_app`), the release prepared for an embedded host with one job and one
schedule, and the operator's locked environment that prints the job definitions."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from host_locks import UMF_RUNTIME
from workspace_host_build import (
    Person,
    build_wheels,
    release,
    restamp,
)
from workspace_host_names import HostNames, app_info, remote, workspace
from workspace_host_run import RUN_SECONDS, run_job
from workspace_stores import ROOT, databricks

JOB_SCHEMA = "batten_job"
JOB_COMPONENTS = ["audit", "permissions"]
APP_WHEEL = "batten-probe-job"
APP_ENTRY = f"{APP_WHEEL}:{APP_WHEEL}"
FOLDER = "job-release"
EVERY_FIVE_MINUTES = "*/5 * * * *"
MAX_RUNS = 5000


def job_wheel(wheels: Path, scope: str, stamp: str) -> None:
    """The application's wheel, with the name of the secret scope it reads written into it."""
    with tempfile.TemporaryDirectory() as scratch:
        source = Path(scratch) / "job_app"
        shutil.copytree(ROOT / "scripts/probes/job_app", source)
        (source / "batten_probe_job/scope").write_text(scope)
        subprocess.run(
            ["uv", "build", "--wheel", str(source), "--out-dir", scratch],
            check=True,
            capture_output=True,
        )
        (built,) = Path(scratch).glob("*.whl")
        shutil.copy(built, wheels / built.name)
    restamp(next(wheels.glob("batten_probe_job-*.whl")), stamp)


def prepare_job_release(
    folder: Path, person: Person, principal: str, host: str, names: HostNames
) -> str:
    """The fabricated release prepared for an embedded host: `write` runs as the service
    principal, which holds `admin`, from one job and one five-minute schedule."""
    from batten.hosting.databricks._preparation import prepare
    from batten.hosting.databricks._relational import data_binding

    release(folder)
    service = f"service-principal:{principal}"
    (folder / "identities.json").write_text(
        json.dumps({
            "identityBindings": [
                {
                    "principal": f"user:{person.email}",
                    "subject": person.subject,
                    "key": "business-key",
                },
                {"principal": service, "subject": principal, "key": "service-key"},
            ],
            "roles": [
                {"role": "member", "principals": [f"user:{person.email}"]},
                {"role": "admin", "principals": [service]},
            ],
        })
    )
    (folder / "capabilities.json").write_text(
        json.dumps({
            "hooks": ["write"],
            "stores": {
                "schema": JOB_SCHEMA,
                "components": JOB_COMPONENTS,
                "sharesApplicationData": True,
            },
        })
    )
    (folder / "jobs.json").write_text(
        json.dumps({
            "jobs": [{"id": "stamp", "function": "write", "timeout_ms": 120_000}],
            "schedules": [
                {
                    "id": "tick",
                    "function": "write",
                    "when": EVERY_FIVE_MINUTES,
                    "timezone": "UTC",
                }
            ],
            "prefix": names.job_prefix,
            "resource": f"jobs:workspace/{names.folder}",
        })
    )
    settings = {
        "connection": "lakebase",
        "endpoint": names.endpoint,
        "host": host,
        "database": "databricks_postgres",
    }
    return prepare(
        folder / "app.bab",
        folder / "deployment",
        folder / "identities.json",
        f"postgres:{names.project}/ledger",
        folder / "jobs.json",
        folder / "capabilities.json",
        data_binding("batten.umf_postgres.hosted", settings),
        mode="embedded",
        wheels=folder / "wheels",
        authors=["user:author@example.invalid"],
    )


def operator_environment(root: Path, wheels: Path) -> Path:
    """The operator's locked environment (ADR-025) on this machine: Python 3.11, installed with
    pip from the hash-checked file, Batten's wheels and UMF's released migration runtime."""
    from batten.hosting.databricks._install import write_operator_install

    venv = root / "operator"
    python = subprocess.run(
        ["uv", "python", "find", "3.11"], check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run([python, "-m", "venv", str(venv)], check=True, capture_output=True)
    work = root / "operator-install"
    (work / "wheels").mkdir(parents=True, exist_ok=True)
    for built in wheels.glob("novirhyza_batten*.whl"):
        shutil.copy(built, work / "wheels" / built.name)
    with urllib.request.urlopen(UMF_RUNTIME.url) as response:
        (work / UMF_RUNTIME.url.rsplit("/", 1)[1]).write_bytes(response.read())
    write_operator_install(work / "requirements.txt", work / "wheels")
    subprocess.run(
        [
            str(venv / "bin/python"),
            "-m",
            "pip",
            "install",
            "--quiet",
            "--find-links",
            str(work),
            "-r",
            "requirements.txt",
        ],
        check=True,
        capture_output=True,
        cwd=work,
    )
    return venv


def stage_job(profile: str, names: HostNames, root: Path) -> str:
    """Everything the job needs under `root / FOLDER`; returns the environment digest."""
    email, scim, workspace_id = workspace(profile)
    endpoint = json.loads(
        databricks(profile, "postgres", "get-endpoint", names.endpoint)
    )
    folder = root / FOLDER
    wheels, stamp = build_wheels(folder)
    job_wheel(wheels, names.scope, stamp)
    principal = app_info(profile, names.apps[0])["client_id"]
    digest = prepare_job_release(
        folder,
        Person(email, f"{scim}@{workspace_id}"),
        principal,
        endpoint["status"]["hosts"]["host"],
        names,
    )
    (folder / "digest.txt").write_text(digest)
    return digest


def job_ids(profile: str, names: HostNames) -> list[int]:
    found: list[int] = []
    for name in names.job_names:
        listing = json.loads(
            databricks(profile, "jobs", "list", "--name", name) or "[]"
        )
        found += [int(item["job_id"]) for item in listing]
    return found


def run_records(profile: str, names: HostNames) -> list[int]:
    """Every run record of this set, of any run type and whether or not its job still exists:
    a job's runs stay listed after the job is deleted. Job runs carry the job's name and
    one-time runs the name they were submitted with, both beginning with the set's name."""
    found: list[int] = []
    offset = 0
    while offset < MAX_RUNS:
        page = json.loads(
            databricks(
                profile, "jobs", "list-runs", "--limit", "25", "--offset", str(offset)
            )
            or "[]"
        )
        if isinstance(page, dict):
            page = page.get("runs", [])
        if not page:
            break
        found += [
            int(item["run_id"])
            for item in page
            if re.match(
                rf"{re.escape(names.folder)}([-.]|$)", str(item.get("run_name", ""))
            )
        ]
        offset += len(page)
    return list(dict.fromkeys(found))


def delete_jobs(profile: str, names: HostNames) -> None:
    """Delete the jobs, then every run record of the set: deleting a job leaves its runs listed."""
    for job_id in job_ids(profile, names):
        databricks(profile, "jobs", "delete", str(job_id), check=False)
    for run_id in run_records(profile, names):
        databricks(profile, "jobs", "delete-run", str(run_id), check=False)


def definitions(
    root: Path, operator: Path, names: HostNames, user: str, digest: str
) -> dict[str, dict[str, object]]:
    """What `job-definitions` prints in the operator's environment, with the task template that
    sets `max_retries: 0` and `disable_auto_optimization: true`, and the job environment that
    installs the declared wheels from the workspace (the printed definitions carry neither)."""
    folder = root / FOLDER
    base = f"/Workspace/Users/{user}/{names.folder}/{FOLDER}"
    template = folder / "task-template.json"
    template.write_text(
        json.dumps({
            "environment_key": "default",
            "max_retries": 0,
            "disable_auto_optimization": True,
        })
    )
    done = subprocess.run(
        [
            str(operator / "bin/python"),
            "-P",
            "-m",
            "batten.hosting.databricks",
            "job-definitions",
            "app.bab",
            "deployment",
            "--task-template",
            str(template),
            "--bundle-path",
            f"{base}/app.bab",
            "--deployment-path",
            f"{base}/deployment",
            "--entry-point",
            APP_ENTRY,
        ],
        capture_output=True,
        text=True,
        cwd=folder,
        env={
            "PATH": "/usr/bin:/bin",
            "BATTEN_ENVIRONMENT_SHA256": digest,
            "BATTEN_POSTGRES_RESOURCE": f"postgres:{names.project}/ledger",
        },
    )
    if done.returncode:
        raise RuntimeError(f"job-definitions failed: {done.stderr.strip()[:2000]}")
    requirements = (
        (folder / "requirements.txt")
        .read_text()
        .replace("./wheels/", f"{base}/wheels/")
    )
    (folder / "job-requirements.txt").write_text(requirements)
    found: dict[str, dict[str, object]] = json.loads(done.stdout)
    for item in found.values():
        item["environments"] = [
            {
                "environment_key": "default",
                "spec": {
                    "environment_version": "2",
                    "dependencies": [f"-r {base}/job-requirements.txt"],
                },
            }
        ]
    return found


def create_jobs(profile: str, found: dict[str, dict[str, object]]) -> list[int]:
    ids: list[int] = []
    for item in found.values():
        made = databricks(profile, "jobs", "create", "--json", json.dumps(item))
        ids.append(int(json.loads(made)["job_id"]))
    return ids


def start(profile: str, job_id: int, run_key: str) -> int:
    """Start one run with a run key and wait for it; print its state and what it logged."""
    parameters = {"function": "write", "run_key": run_key}
    started = databricks(
        profile,
        "jobs",
        "run-now",
        "--no-wait",
        "--json",
        json.dumps({"job_id": job_id, "job_parameters": parameters}),
    )
    run_id = json.loads(started)["run_id"]
    deadline = time.monotonic() + RUN_SECONDS
    while True:
        run = json.loads(databricks(profile, "jobs", "get-run", str(run_id)))
        if run["state"].get("life_cycle_state") in {
            "TERMINATED",
            "SKIPPED",
            "INTERNAL_ERROR",
        }:
            break
        if time.monotonic() > deadline:
            databricks(profile, "jobs", "cancel-run", str(run_id), check=False)
            print(f"gave up waiting for run {run_id} and cancelled it", file=sys.stderr)
            return 1
        time.sleep(15)
    print(
        f"run {run_id}: {run['state'].get('result_state')} {run['state'].get('state_message', '')}"
    )
    out = json.loads(
        databricks(
            profile,
            "jobs",
            "get-run-output",
            str(run["tasks"][0]["run_id"]),
            check=False,
        )
        or "{}"
    )
    logs = str(out.get("logs", ""))
    shown = [
        x
        for x in logs.splitlines()
        if x.startswith(("machine ", "write ran", "{")) or "job refused" in x
    ]
    print("\n".join(line[:600] for line in shown))
    return 0 if run["state"].get("result_state") == "SUCCESS" else 1


def embedded_job(profile: str, names: HostNames, root: Path) -> int:
    """Stage the release, print and create the job definitions as the operator would, run the
    job once and report. Creating the job needs `servicePrincipal.user` on the App's service
    principal; the refusal is printed as it comes."""
    digest = stage_job(profile, names, root)
    wheels = root / FOLDER / "wheels"
    operator = operator_environment(root, wheels)
    user = workspace(profile)[0]
    found = definitions(root, operator, names, user, digest)
    target = f"{remote(profile, names)}/{FOLDER}"
    databricks(profile, "workspace", "delete", target, "--recursive", check=False)
    databricks(
        profile, "workspace", "import-dir", str(root / FOLDER), target, "--overwrite"
    )
    provision: list[dict[str, object]] = [
        {"do": "provision", "schema": JOB_SCHEMA, "components": JOB_COMPONENTS}
    ]
    if run_job(profile, names, provision):
        return 1
    try:
        stamp = create_jobs(profile, found)[0]
    except RuntimeError as error:
        print(f"creating the job was refused: {error}", file=sys.stderr)
        return 1
    return start(profile, stamp, f"run-{int(time.time())}")
