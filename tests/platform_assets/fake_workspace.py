"""A fake Databricks workspace for the bundle provider: workspace files, a bundle deploy that
reads a JSON `databricks.yml`, Unity Catalog tables with grants, job runs and fault injection.
Fabricated names only."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping

from batten.platform.databricks import Marker, Operation, ResourceState, RunState

OUTAGE = OSError("workspace unavailable")


def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


class FakeWorkspace:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.markers: dict[str, Marker] = {}
        self.live: dict[str, str] = {}  # native id -> fingerprint
        self.tables: dict[str, tuple[str, ...]] = {}
        self.grants: dict[str, frozenset[str]] = {}
        self.runs: dict[str, RunState] = {}
        self.on_run: dict[str, Callable[[], None]] = {}
        self.run_results: dict[str, str] = {}
        self.log: list[str] = []
        self.fail_deploy_after_effect = False
        self.fail_deploy_before_effect = False
        self.fail_marker_writes = False

    # -- reads --------------------------------------------------------------------

    async def packages(self, root: str) -> Mapping[str, Marker]:
        prefix = root.rstrip("/") + "/"
        return {
            k[len(prefix) :]: m for k, m in self.markers.items() if k.startswith(prefix)
        }

    async def read_marker(self, root: str) -> Marker | None:
        return self.markers.get(root)

    async def resources(
        self, found: Mapping[str, str]
    ) -> Mapping[str, ResourceState | None]:
        return {
            key: ResourceState(native, self.live[native])
            if native in self.live
            else None
            for key, native in found.items()
        }

    async def exists(self, securable: str) -> bool:
        kind, _, name = securable.partition(":")
        if kind == "job":
            return name in self.live
        return name.partition(":")[2] in self.tables or name in self.tables

    async def columns(self, securable: str) -> tuple[str, ...]:
        return self.tables.get(securable.rpartition(":")[2], ())

    async def effective(self, securable: str) -> frozenset[str]:
        return self.grants.get(securable.rpartition(":")[2], frozenset())

    async def last_run(self, job: str) -> RunState | None:
        return self.runs.get(job)

    # -- writes -------------------------------------------------------------------

    async def write_tree(self, root: str, files: Mapping[str, bytes]) -> None:
        self.log.append(f"tree {root}")
        for name, body in files.items():
            self.files[f"{root}/{name}"] = body

    async def deploy_bundle(self, root: str, target: str) -> Operation:
        if self.fail_deploy_before_effect:
            raise OUTAGE
        entry = next(
            v
            for k, v in self.files.items()
            if k.startswith(root + "/") and k.endswith("databricks.yml")
        )
        doc = json.loads(entry)
        found: dict[str, str] = {}
        for kind, items in doc.get("resources", {}).items():
            for key, spec in items.items():
                native = self.native(root, kind[:-1], key)
                self.live[native] = _hash(spec)
                found[f"{kind}.{key}"] = native
        self.log.append(f"deploy {root}")
        if self.fail_deploy_after_effect:
            raise OUTAGE
        return Operation(f"op-{len(self.log)}", found)

    async def write_marker(self, root: str, marker: Marker) -> None:
        if self.fail_marker_writes:
            raise OUTAGE
        self.markers[root] = marker

    async def run_job(self, job: str, run_key: str) -> RunState:
        if run_key in self.runs:  # one run per idempotency token
            return self.runs[run_key]
        self.log.append(f"run {job}")
        outcome = self.run_results.get(job, "succeeded")
        if outcome == "succeeded" and job in self.on_run:
            self.on_run[job]()
        state = RunState(f"run-{len(self.log)}", outcome, time.time())
        self.runs[run_key] = state
        self.runs[job] = state
        return state

    @staticmethod
    def native(root: str, kind: str, key: str) -> str:
        """The synthetic native ID a deploy gives `resources.<kind>.<key>` under `root`."""
        return f"{kind}-{_hash([root, key])[:8]}"

    # -- out-of-band changes ---------------------------------------------------------

    def edit_job(self, native: str) -> None:
        self.live[native] = "edited"

    def delete(self, native: str) -> None:
        self.live.pop(native, None)
