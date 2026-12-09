"""The real `BundleApi`: workspace REST reads and writes plus the pinned `databricks` CLI.

Every endpoint path, field and CLI output shape here is an assumption about the Databricks
API that a run on the dev workspace has to confirm (the design lists each as a probe); the
unit tests drive it through a fake `Rest`. Nothing here deletes: no destroy, no `DELETE`."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from subprocess import run
from typing import Any

from batten.platform.databricks import Marker, Operation, ResourceState, RunState

MARKER = ".batten-digest"
Rest = Callable[[str, str, Mapping[str, Any] | None], Mapping[str, Any]]
"""`rest(method, path, params_or_body)`; raises `LookupError` for a 404."""
Cli = Callable[[list[str], Path], str]
TERMINAL = {"TERMINATED", "SKIPPED", "INTERNAL_ERROR"}
KINDS = {"jobs", "pipelines", "schemas", "volumes"}
# A schema's `updated_at` moves a second or two after a volume is created in it (measured on
# the dev workspace), so a fingerprint of the whole body is stale as soon as a bundle that
# declares both has deployed. Fingerprint the definition only.
DEFINITION = (
    "name",
    "catalog_name",
    "schema_name",
    "comment",
    "owner",
    "volume_type",
    "storage_location",
    "storage_root",
    "properties",
    "enable_predictive_optimization",
)


def run_cli(argv: list[str], cwd: Path) -> str:
    done = run(argv, cwd=cwd, capture_output=True, text=True, check=False, timeout=900)
    if done.returncode != 0:
        raise OSError("databricks CLI failed")  # stdout and stderr stay out of logs
    return done.stdout


def _marker_text(marker: Marker) -> bytes:
    return json.dumps(marker.__dict__, sort_keys=True, default=list).encode()


def _parse(raw: bytes) -> Marker:
    body = json.loads(raw)
    return Marker(
        body["digest"],
        body.get("operation", ""),
        body.get("resources", {}),
        body.get("fingerprints", {}),
        tuple(body.get("phases", ())),
    )


class WorkspaceApi:
    """`BundleApi` for one workspace. `stage` is a local directory the operator's CLI deploys
    from; `profile` and `cli` are the operator's (the app never builds this class)."""

    def __init__(
        self,
        rest: Rest,
        *,
        profile: str,
        stage: Path | None = None,
        cli: Cli = run_cli,
        sleep: Callable[[float], None] = time.sleep,
        poll_seconds: float = 5.0,
        run_deadline: float = 1800.0,
    ) -> None:
        self._rest, self._profile, self._cli = rest, profile, cli
        self._stage = stage or Path(tempfile.mkdtemp(prefix="batten-platform-"))
        self._sleep, self._poll, self._deadline = sleep, poll_seconds, run_deadline
        self._principal: str | None = None

    async def _call(
        self, method: str, path: str, data: Mapping[str, Any] | None = None
    ):
        return await asyncio.to_thread(self._rest, method, path, data)

    async def _try(self, method: str, path: str, data: Mapping[str, Any] | None = None):
        try:
            return await self._call(method, path, data)
        except LookupError:
            return None

    # -- reads --------------------------------------------------------------------

    async def read_marker(self, root: str) -> Marker | None:
        found = await self._try(
            "GET",
            "/api/2.0/workspace/export",
            {"path": f"{root}/{MARKER}", "format": "AUTO"},
        )
        return None if found is None else _parse(base64.b64decode(found["content"]))

    async def packages(self, root: str) -> Mapping[str, Marker]:
        listed = await self._try("GET", "/api/2.0/workspace/list", {"path": root})
        found: dict[str, Marker] = {}
        for item in (listed or {}).get("objects", []):
            if item.get("object_type") == "DIRECTORY":
                name = str(item["path"]).rsplit("/", 1)[-1]
                marker = await self.read_marker(f"{root.rstrip('/')}/{name}")
                if marker is not None:
                    found[name] = marker
        return found

    async def resources(
        self, found: Mapping[str, str]
    ) -> Mapping[str, ResourceState | None]:
        return {key: await self._resource(key, native) for key, native in found.items()}

    async def _resource(self, key: str, native: str) -> ResourceState | None:
        kind = key.partition(".")[0]
        paths = {
            "jobs": ("/api/2.1/jobs/get", {"job_id": native}),
            "pipelines": (f"/api/2.0/pipelines/{native}", None),
            "schemas": (f"/api/2.1/unity-catalog/schemas/{native}", None),
            "volumes": (f"/api/2.1/unity-catalog/volumes/{native}", None),
        }
        if kind not in paths:
            return None
        body = await self._try("GET", *paths[kind])
        if body is None:
            return None
        stable = body.get("settings", body.get("spec"))
        if stable is None:
            stable = {k: body[k] for k in DEFINITION if k in body}
        text = json.dumps(stable, sort_keys=True)
        return ResourceState(native, hashlib.sha256(text.encode()).hexdigest()[:16])

    async def exists(self, securable: str) -> bool:
        return await self._securable(securable) is not None

    async def _securable(self, securable: str) -> Mapping[str, Any] | None:
        kind, _, name = securable.rpartition(":")
        if kind == "job":
            return await self._try("GET", "/api/2.1/jobs/get", {"job_id": name})
        path = "tables" if kind == "uc:table" else "volumes"
        return await self._try("GET", f"/api/2.1/unity-catalog/{path}/{name}")

    async def columns(self, securable: str) -> tuple[str, ...]:
        body = await self._securable(securable) or {}
        return tuple(str(c["name"]) for c in body.get("columns", []))

    async def effective(self, securable: str) -> frozenset[str]:
        if self._principal is None:
            me = await self._call("GET", "/api/2.0/preview/scim/v2/Me")
            self._principal = str(me["userName"])
        kind = "table" if securable.startswith("uc:table:") else "volume"
        body = await self._call(
            "GET",
            f"/api/2.1/unity-catalog/effective-permissions/{kind}/{securable.rpartition(':')[2]}",
            {"principal": self._principal},
        )
        return frozenset(
            str(p["privilege"])
            for a in body.get("privilege_assignments", [])
            for p in a.get("privileges", [])
        )

    async def last_run(self, job: str) -> RunState | None:
        body = await self._call(
            "GET", "/api/2.1/jobs/runs/list", {"job_id": job, "limit": 1}
        )
        runs = body.get("runs", [])
        return self._state(runs[0]) if runs else None

    @staticmethod
    def _state(run: Mapping[str, Any]) -> RunState:
        state = run.get("state", {})
        life, result = state.get("life_cycle_state"), state.get("result_state")
        outcome = (
            "running"
            if life not in TERMINAL
            else "succeeded"
            if result == "SUCCESS"
            else "failed"
        )
        return RunState(
            str(run["run_id"]), outcome, float(run.get("end_time", 0)) / 1000
        )

    # -- writes (operator only) -----------------------------------------------------

    async def write_tree(self, root: str, files: Mapping[str, bytes]) -> None:
        target = self._stage / hashlib.sha256(root.encode()).hexdigest()[:16]
        for name, body in files.items():
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)

    async def deploy_bundle(self, root: str, target: str) -> Operation:
        directory = self._stage / hashlib.sha256(root.encode()).hexdigest()[:16]
        entry = next(directory.rglob("databricks.yml")).parent
        base = ["databricks", "--profile", self._profile]
        await asyncio.to_thread(
            self._cli, [*base, "bundle", "deploy", "-t", target], entry
        )
        summary = await asyncio.to_thread(
            self._cli,
            [*base, "bundle", "summary", "-t", target, "--output", "json"],
            entry,
        )
        resources = json.loads(summary).get("resources", {})
        found = {
            f"{kind}.{key}": str(item["id"])
            for kind, items in resources.items()
            if kind in KINDS
            for key, item in items.items()
            if item.get("id")
        }
        return Operation(hashlib.sha256(summary.encode()).hexdigest()[:16], found)

    async def write_marker(self, root: str, marker: Marker) -> None:
        await self._call("POST", "/api/2.0/workspace/mkdirs", {"path": root})
        await self._call(
            "POST",
            "/api/2.0/workspace/import",
            {
                "path": f"{root}/{MARKER}",
                "format": "AUTO",
                "overwrite": True,
                "content": base64.b64encode(_marker_text(marker)).decode(),
            },
        )

    async def run_job(self, job: str, run_key: str) -> RunState:
        token = hashlib.sha256(run_key.encode()).hexdigest()[:64]
        started = await self._call(
            "POST",
            "/api/2.1/jobs/run-now",
            {"job_id": int(job), "idempotency_token": token},
        )
        end = time.monotonic() + self._deadline
        while time.monotonic() < end:
            run = await self._call(
                "GET", "/api/2.1/jobs/runs/get", {"run_id": started["run_id"]}
            )
            state = self._state(run)
            if state.result != "running":
                return state
            await asyncio.to_thread(self._sleep, self._poll)
        return RunState(str(started["run_id"]), "running")
