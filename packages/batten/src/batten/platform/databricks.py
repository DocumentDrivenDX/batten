"""The Databricks bundle provider for platform assets (format `batten.databricks.bundle/1`).

One package is one bundle under `<root_path>/<package>/`: a JSON `databricks.yml` entry and
its sources, deployed with `bundle deploy`, and a `.batten-digest` marker written last. The
marker records the package digest, the native operation, the native resource IDs, a
fingerprint of each resource at deploy time and the initialization phases that have run.
Staleness and drift are read from live state, never from the bundle tool's own state, which
does not look at the workspace.

This module imports no SDK and no subprocess code. `BundleApi` is the whole outside world:
`batten.hosting.databricks` supplies the real one, a test supplies a fake, and `ReadOnly`
wraps either for the application, which inspects and never applies. There is no delete path:
the plan has no `delete` action and `BundleApi` has no delete method.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Protocol

from batten.platform import AssetError, NativeUnsettled, Observed, Ref

FORMAT = ("batten.databricks.bundle", "1")
PROVIDER = "batten.databricks.platform"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*")
_REF = re.compile(r"(uc:table|uc:volume|job):([A-Za-z0-9_.-]+)")


# -- the admitted subset of databricks.yml ----------------------------------------------
# The entry file must be JSON, which every YAML parser reads, so no YAML dependency is
# needed. Resources are limited to jobs, pipelines, schemas and volumes. Anything that could
# run code on the operator's machine, or create a resource Batten does not own (tables, for
# one), is refused before the first native call.

KINDS = frozenset({"jobs", "pipelines", "schemas", "volumes"})
TOP = frozenset({"bundle", "variables", "resources", "targets", "workspace"})
FORBIDDEN = frozenset({
    "artifacts",
    "scripts",
    "sync",
    "include",
    "run_as",
    "permissions",
})
ENTRY = "databricks.yml"


def _unsupported(detail: str) -> AssetError:
    return AssetError("asset_unsupported", detail)


def _walk(node: object, depth: int = 0) -> None:
    if depth > 24:
        raise _unsupported("bundle nesting")
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key in FORBIDDEN:
                raise _unsupported(f"bundle key {key}")
            if key == "lookup":
                raise _unsupported("bundle variable lookup")
            _walk(value, depth + 1)
    elif isinstance(node, list):
        for item in node:
            _walk(item, depth + 1)


def _kinds(resources: object) -> dict[str, list[str]]:
    if not isinstance(resources, Mapping):
        raise _unsupported("bundle resources")
    found: dict[str, list[str]] = {}
    for kind, items in resources.items():
        if kind not in KINDS or not isinstance(items, Mapping):
            raise _unsupported(f"resource kind {kind}")
        found[kind] = sorted(str(key) for key in items)
    return found


def parse_bundle(files: Mapping[str, bytes]) -> dict[str, list[str]]:
    """The resource keys per kind of the package's entry file, or `asset_unsupported`."""
    entries = [name for name in files if name == ENTRY or name.endswith("/" + ENTRY)]
    if len(entries) != 1:
        raise _unsupported("bundle entry")
    try:
        doc = json.loads(files[entries[0]])
    except ValueError:
        raise _unsupported("bundle entry is not JSON") from None
    if not isinstance(doc, Mapping) or not set(doc) <= TOP:
        raise _unsupported("bundle top-level key")
    _walk(doc)
    found = _kinds(doc.get("resources", {}))
    targets = doc.get("targets", {})
    if not isinstance(targets, Mapping):
        raise _unsupported("bundle targets")
    for target in targets.values():
        if isinstance(target, Mapping) and "resources" in target:
            for kind, keys in _kinds(target["resources"]).items():
                found.setdefault(kind, []).extend(keys)
    return found


@dataclass(frozen=True)
class Marker:
    digest: str
    operation: str = ""
    resources: Mapping[str, str] = field(
        default_factory=dict
    )  # "jobs.key" -> native ID
    fingerprints: Mapping[str, str] = field(default_factory=dict)
    phases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Operation:
    operation_id: str
    resources: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ResourceState:
    """A live read: `fingerprint` is a hash of the job or pipeline settings, or the
    `updated_at` of a schema or volume."""

    native_id: str
    fingerprint: str


@dataclass(frozen=True)
class RunState:
    run_id: str
    result: str  # succeeded | failed | running
    finished_at: float = 0.0


class BundleApi(Protocol):
    """Reads are used by the application and the operator; writes only by the operator."""

    async def packages(self, root: str) -> Mapping[str, Marker]: ...

    async def read_marker(self, root: str) -> Marker | None: ...

    async def resources(
        self, found: Mapping[str, str]
    ) -> Mapping[str, ResourceState | None]: ...

    async def exists(self, securable: str) -> bool: ...

    async def columns(self, securable: str) -> tuple[str, ...]: ...

    async def effective(self, securable: str) -> frozenset[str]: ...

    async def last_run(self, job: str) -> RunState | None: ...

    async def write_tree(self, root: str, files: Mapping[str, bytes]) -> None: ...

    async def deploy_bundle(self, root: str, target: str) -> Operation: ...

    async def write_marker(self, root: str, marker: Marker) -> None: ...

    async def run_job(self, job: str, run_key: str) -> RunState: ...


class ReadOnly:
    """The application's view: every write is `asset_denied`."""

    def __init__(self, api: BundleApi) -> None:
        self._api = api

    async def packages(self, root: str) -> Mapping[str, Marker]:
        return await self._api.packages(root)

    async def read_marker(self, root: str) -> Marker | None:
        return await self._api.read_marker(root)

    async def resources(
        self, found: Mapping[str, str]
    ) -> Mapping[str, ResourceState | None]:
        return await self._api.resources(found)

    async def exists(self, securable: str) -> bool:
        return await self._api.exists(securable)

    async def columns(self, securable: str) -> tuple[str, ...]:
        return await self._api.columns(securable)

    async def effective(self, securable: str) -> frozenset[str]:
        return await self._api.effective(securable)

    async def last_run(self, job: str) -> RunState | None:
        return await self._api.last_run(job)

    async def write_tree(self, root: str, files: Mapping[str, bytes]) -> None:
        raise AssetError("asset_denied", "read-only")

    async def deploy_bundle(self, root: str, target: str) -> Operation:
        raise AssetError("asset_denied", "read-only")

    async def write_marker(self, root: str, marker: Marker) -> None:
        raise AssetError("asset_denied", "read-only")

    async def run_job(self, job: str, run_key: str) -> RunState:
        raise AssetError("asset_denied", "read-only")


@dataclass(frozen=True)
class Check:
    """A typed readiness check. `kind` is `exists`, `columns` (all of `columns` present) or
    `last_run_succeeded` (within `max_age` seconds). Nothing here is executed from app bytes."""

    kind: str
    columns: tuple[str, ...] = ()
    max_age: float = 0.0

    def __post_init__(self) -> None:
        if self.kind not in {"exists", "columns", "last_run_succeeded"}:
            raise ValueError("unknown readiness check")


@dataclass(frozen=True)
class Limits:
    files: int = 200
    file_bytes: int = 1_048_576
    total_bytes: int = 8 * 1_048_576
    resources: int = 100


@dataclass(frozen=True)
class Binding:
    """The operator's side: no credentials. `outputs` maps `<package>/<output>` to the
    native securable (`uc:table:cat.schema.t`, `uc:volume:...`, `job:<id>`); `access_map`
    maps a declared access to a Unity Catalog privilege (`read` -> `SELECT`)."""

    root_path: str
    target: str
    environment: str
    catalogs: frozenset[str]
    outputs: Mapping[str, str] = field(default_factory=dict)
    access_map: Mapping[str, str] = field(default_factory=dict)
    readiness: Mapping[str, Check] = field(
        default_factory=dict
    )  # predicate sha -> check
    limits: Limits = field(default_factory=Limits)


def _digest(parts: object) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()


class BundleProvider:
    name = PROVIDER
    formats = frozenset({FORMAT})

    def __init__(
        self, api: BundleApi, binding: Binding, clock: Callable[[], float] = time.time
    ) -> None:
        self._api, self._bind, self._now = api, binding, clock
        self.handles: dict[str, str] = {}

    def _root(self, package: str) -> str:
        if _NAME.fullmatch(package) is None:
            raise AssetError("asset_invalid", "name")
        return f"{self._bind.root_path.rstrip('/')}/{package}"

    @staticmethod
    def _native(package: str, resources: Mapping[str, str]) -> str:
        return f"{package}@{_digest(sorted(resources.items()))[:12]}"

    async def _live(self, marker: Marker) -> bool:
        """Every recorded resource exists and still has its deploy-time fingerprint."""
        states = await self._api.resources(marker.resources)
        for key, wanted in marker.fingerprints.items():
            state = states.get(key)
            if state is None or state.fingerprint != wanted:
                return False
        return all(states.get(key) is not None for key in marker.resources)

    async def revision(self) -> str:
        """A hash of every marker under the root and of each resource's live state."""
        seen = []
        for package, marker in sorted(
            (await self._api.packages(self._bind.root_path)).items()
        ):
            states = await self._api.resources(marker.resources)
            live = sorted((k, s.fingerprint if s else "") for k, s in states.items())
            seen.append((package, marker.digest, marker.operation, marker.phases, live))
        return _digest(seen)

    async def observe(self, package: str) -> Observed | None:
        marker = await self._api.read_marker(self._root(package))
        if marker is None:
            return None
        digest = marker.digest if await self._live(marker) else "drift:" + marker.digest
        native = self._native(package, marker.resources)
        return Observed(digest, native, frozenset(marker.phases))

    async def check(self, package: str, files: Mapping[str, bytes]) -> None:
        self._root(package)
        limits = self._bind.limits
        if (
            len(files) > limits.files
            or any(len(b) > limits.file_bytes for b in files.values())
            or sum(map(len, files.values())) > limits.total_bytes
            or any(_NAME.fullmatch(n) is None for n in files)
        ):
            raise AssetError("asset_unsupported", "package size or name")
        found = parse_bundle(files)
        if sum(map(len, found.values())) > limits.resources:
            raise AssetError("asset_unsupported", "resource count")

    async def deploy(
        self, package: str, digest: str, files: Mapping[str, bytes]
    ) -> str:
        root = self._root(package)
        await self._api.write_tree(root, files)
        try:
            op = await self._api.deploy_bundle(root, self._bind.target)
        except Exception as error:
            raise NativeUnsettled(getattr(error, "operation", "")) from None
        states = await self._api.resources(op.resources)
        prints = {k: s.fingerprint for k, s in states.items() if s is not None}
        await self._api.write_marker(
            root, Marker(digest, op.operation_id, op.resources, prints)
        )
        return self._native(package, op.resources)

    async def run_phase(
        self, package: str, digest: str, phase: str, run_key: str
    ) -> str:
        root = self._root(package)
        marker = await self._api.read_marker(root)
        job = marker.resources.get(f"jobs.{phase}") if marker is not None else None
        if marker is None or marker.digest != digest or job is None:
            raise AssetError("asset_invalid", "phase")
        if phase in marker.phases:
            return ""
        state = await self._api.run_job(job, run_key)
        if state.result != "succeeded":
            raise NativeUnsettled(state.run_id)
        await self._api.write_marker(
            root, replace(marker, phases=(*marker.phases, phase))
        )
        return state.run_id

    # -- inspection ---------------------------------------------------------------

    def supports_predicates(self, predicates: set[Ref]) -> bool:
        return all(p.sha256 in self._bind.readiness for p in predicates)

    def output(self, native: str, output: str) -> str:
        package = native.partition("@")[0]
        return self._bind.outputs.get(f"{package}/{output}", "")

    def opaque(self, ref: str) -> str:
        handle = "ref-" + _digest([self._bind.environment, ref])[:24]
        self.handles[handle] = ref
        return handle

    def _securable(self, ref: str) -> str:
        found = _REF.fullmatch(ref)
        if found is None:
            raise AssetError("asset_denied")
        name = found.group(2)
        if found.group(1) != "job" and name.split(".")[0] not in self._bind.catalogs:
            raise AssetError("asset_denied")
        return f"{found.group(1)}:{name}"

    async def ready(self, ref: str, predicate: Ref) -> bool:
        check = self._bind.readiness.get(predicate.sha256)
        secure = self._securable(ref)
        if check is None or not await self._api.exists(secure):
            return False
        if check.kind == "columns":
            return set(check.columns) <= set(await self._api.columns(secure))
        if check.kind == "last_run_succeeded":
            run = await self._api.last_run(secure.partition(":")[2])
            return (
                run is not None
                and run.result == "succeeded"
                and (
                    not check.max_age or run.finished_at + check.max_age >= self._now()
                )
            )
        return True

    async def permits(self, ref: str, access: tuple[str, ...]) -> bool:
        secure = self._securable(ref)
        mapped = {self._bind.access_map.get(a) for a in access}
        if None in mapped:
            return False
        return mapped <= await self._api.effective(secure)


__all__ = [
    "FORMAT",
    "PROVIDER",
    "Binding",
    "BundleApi",
    "BundleProvider",
    "Check",
    "Limits",
    "Marker",
    "Operation",
    "ReadOnly",
    "ResourceState",
    "RunState",
]
