"""The platform-assets probe: the Databricks bundle provider with the real `databricks bundle
deploy`, a SQLite ledger and the operator's own profile. Called by `workspace_data_plane.py`."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from batten.hosting.databricks._bundle import WorkspaceApi
from batten.hosting.databricks._platform_cli import rest_over_cli
from batten.platform import (
    Approval,
    AssetError,
    Context,
    DeploymentService,
    Manifest,
    Plan,
    Receipt,
    Release,
    parse_manifest,
    parse_release,
)
from batten.platform.databricks import Binding, BundleProvider, Check
from batten.platform.sqlite import SqliteLedger
from databricks.sdk import WorkspaceClient
from databricks.sdk.service import jobs

Report = Callable[[str, bool, object], None]


def asset_documents(me: str, token: str) -> dict[str, object]:
    schema, output = (
        f"batten_test_assets_{token}",
        f"dev.batten_test_assets_{token}.items",
    )
    bundle = {
        "bundle": {"name": f"batten-test-assets-{token}"},
        "targets": {"dev": {}},
        "resources": {
            "schemas": {"assets": {"name": schema, "catalog_name": "dev"}},
            "volumes": {
                "files": {
                    "name": f"batten-test-assets-vol-{token}",
                    "catalog_name": "dev",
                    "schema_name": schema,
                    "volume_type": "MANAGED",
                }
            },
            "jobs": {
                "init": {
                    "name": f"batten-test-assets-init-{token}",
                    "tasks": [
                        {
                            "task_key": "t",
                            "environment_key": "e",
                            "spark_python_task": {"python_file": "main.py"},
                        }
                    ],
                    "environments": [
                        {"environment_key": "e", "spec": {"environment_version": "3"}}
                    ],
                }
            },
        },
    }
    main = f"from pyspark.sql import SparkSession\nSparkSession.builder.getOrCreate().sql('CREATE TABLE IF NOT EXISTS {output} (id STRING)')\n"
    files = {
        "assets/databricks.yml": json.dumps(bundle).encode(),
        "assets/main.py": main.encode(),
    }
    return {
        "files": files,
        "output": output,
        "root": f"/Workspace/Users/{me}/batten-test-assets-{token}",
    }


@dataclass
class World:
    service: DeploymentService
    api: WorkspaceApi
    manifest: Manifest
    inventory: dict[str, str]
    files: dict[str, bytes]
    releases: dict[str, Release]
    root: str
    frames: list[dict[str, str]]


def table_output(name: str) -> dict[str, object]:
    return {
        "id": name,
        "interface": {"id": "batten.tables", "version": "1"},
        "contract": {"id": f"contract/{name}", "sha256": "a" * 64},
    }


def build_world(
    w: WorkspaceClient, host: str, token: str, external: str, stage: Path
) -> World:
    me = w.current_user.me().user_name or ""
    docs = asset_documents(me, token)
    files = cast(dict[str, bytes], docs["files"])
    inventory = {n: hashlib.sha256(b).hexdigest() for n, b in files.items()}
    ready = {
        "profile": {"id": "ready.profile", "version": "1"},
        "predicates": {"id": "ready/exists", "sha256": "c" * 64},
    }
    package = {
        "id": "prepare-assets",
        "format": {"id": "batten.databricks.bundle", "version": "1"},
        "entry": {
            "id": "assets/databricks.yml",
            "sha256": inventory["assets/databricks.yml"],
        },
        "sources": [{"id": n, "sha256": h} for n, h in inventory.items()],
        "outputs": [table_output("items")],
        "depends_on": ["ext"],
        "initialize": ["init"],
    }
    outside = {
        "kind": "external",
        "release": {"id": "ext-v1", "sha256": "d" * 64},
        "output": "ext",
    }
    inside = {"kind": "managed", "package": "prepare-assets", "output": "items"}
    manifest = parse_manifest({
        "kind": "platform-assets",
        "requirement": "platform",
        "packages": [package],
        "requirements": [
            {
                **table_output("ext"),
                "required": True,
                "access": ["read"],
                "readiness": ready,
                "source": outside,
            },
            {
                **table_output("items"),
                "required": True,
                "access": ["read", "write"],
                "readiness": ready,
                "source": inside,
            },
        ],
    })
    release = parse_release({
        "id": "ext-v1",
        "sha256": "d" * 64,
        "version": "1",
        "owner": "fabricated",
        "outputs": [table_output("ext")],
    })
    binding = Binding(
        str(docs["root"]),
        "dev",
        "dev",
        frozenset({"dev"}),
        {"prepare-assets/items": f"uc:table:{docs['output']}"},
        {"read": "SELECT", "write": "MODIFY"},
        {"c" * 64: Check("exists")},
    )
    api = WorkspaceApi(
        rest_over_cli(host, "ashlar-dev"), profile="ashlar-dev", stage=stage
    )
    frames: list[dict[str, str]] = []

    async def audit(frame: str, fields: Mapping[str, str]) -> None:
        frames.append({"frame": frame, **fields})

    service = DeploymentService(
        BundleProvider(api, binding),
        SqliteLedger(stage / "ledger.db"),
        b"k" * 32,
        "dev",
        {"ext-v1/ext": f"uc:table:{external}"},
        audit,
    )
    return World(
        service,
        api,
        manifest,
        inventory,
        files,
        {release.ref.id: release},
        binding.root_path,
        frames,
    )


async def platform_probe(
    w: WorkspaceClient, world: World, token: str, report: Report
) -> None:
    who = Context("fabricated-initiator", "fabricated-deployer", True)
    every = frozenset({"create", "update", "initialize"})

    async def plan() -> Plan:
        return await world.service.plan(world.manifest, world.inventory, world.releases)

    async def apply(approved: Plan, request: str) -> Receipt:
        approval = Approval(approved.hash, "fabricated-approver", every)
        return await world.service.apply(
            world.manifest,
            world.inventory,
            world.files,
            approval,
            f"{request}-{token}",
            who,
            world.releases,
        )

    def actions(planned: Plan) -> list[str]:
        return [c.action for c in planned.changes]

    first = await plan()
    steps = [(c.action, list(c.phases)) for c in first.changes]
    report(
        "platform: first plan is a create with the init phase",
        steps == [("create", ["init"])],
        first.hash[:12],
    )
    done = await apply(first, "req-1")
    report(
        "platform: apply deploys the bundle and runs init",
        done.status == "applied"
        and dict(done.phases) == {"prepare-assets/init": "done"},
        done.receipt_id[:12],
    )
    settled = await plan()
    report(
        "platform: the plan after apply has nothing to do",
        actions(settled) == ["none"],
        actions(settled),
    )
    marker = await world.api.read_marker(f"{world.root}/prepare-assets")
    job_id = int((marker.resources if marker else {})["jobs.init"])
    w.jobs.update(job_id, new_settings=jobs.JobSettings(max_concurrent_runs=2))
    drifted = await plan()
    report(
        "platform: a changed job makes the plan an update",
        actions(drifted) == ["update"],
        drifted.hash[:12],
    )
    try:
        await apply(settled, "req-2")
        report("platform: apply with the earlier plan hash is stale", False, "accepted")
    except AssetError as error:
        report(
            "platform: apply with the earlier plan hash is stale",
            error.code == "deployment_stale",
            error.code,
        )
    healed = await apply(drifted, "req-3")
    report(
        "platform: applying the fresh plan heals the drift",
        healed.status == "applied" and actions(await plan()) == ["none"],
        healed.status,
    )
    last = await world.service.current(world.manifest)
    again = await world.service.recover(last, world.manifest, who) if last else None
    report(
        "platform: recover on a finished receipt",
        again is not None and again.status == "applied",
        again and again.status,
    )
    frames = [f["frame"] for f in world.frames]
    report(
        "platform: audit frames for plan, phase, apply and recover",
        {"platform:plan", "platform:phase", "platform:apply", "platform:recover"}
        <= set(frames),
        sorted(set(frames)),
    )
