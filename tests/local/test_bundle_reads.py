"""Reads a bundled app's hook answers: no worker action, no writes (CONTRACT-015)."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from zipfile import ZipFile

import pytest
from batten.asgi import LocalIdentities
from batten.capabilities import InvocationContext
from batten.contracts import (
    ArtifactRef,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.hosting.local._app_cli import _hooked_host, _prepared, fixture_people
from batten.hosting.local._bundle_capabilities import (
    BundleCapabilities,
    bindings,
    bundle_storage,
)
from batten.hosting.local._bundle_reads import (
    NO_ACTION,
    ReadContext,
    ReadRefused,
    read_hook,
)
from batten.hosting.local._grants import Grants
from batten.hosting.local._observations import LocalObservations
from batten.hosting.local._operations import release_operations
from batten.jobs import JobsError
from batten.network.egress import (
    Caps,
    EgressError,
    RawResponse,
    create_egress,
    parse_connections,
)
from batten.nodehook._node import locate
from batten.runtime import Host

FIXTURES = Path(__file__).with_name("bundle_hooks")
ARTIFACT = ArtifactRef("app", "digest")
KEY = "0123456789abcdef0123456789abcdef"
VIEWERS = {"kind": "roles", "roles": ["viewer"]}
DEFINITIONS = {
    "interface": "batten.storage.objects/1",
    "resource": "definitions",
    "operations": ["read", "stat", "write", "list"],
    "features": ["create_only"],
    "concurrency_domain": "adapter_managed",
}
DEFINITION = {"id": "app.trips", "title": "Trips", "modules": [{"id": "trips"}]}
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")


def _gates_network() -> bool:
    try:
        return locate(None).gates_network
    except ValueError:
        return False


UNGATED = not _gates_network()


def settings(reads: object) -> bytes:
    return json.dumps({"storage": [DEFINITIONS], "reads": reads}).encode()


class Worker:
    """Stands in for the prepared worker: records every call that reaches it."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append(call.operation)
        return OperationOutcome("succeeded", call.key or "", {"status": "applied"})

    async def aclose(self) -> None:
        return None


@dataclass
class Served:
    host: Host
    identities: LocalIdentities
    worker: Worker
    data: Path

    async def call(
        self, actor: str, operation: str, inputs: dict[str, object], key: str | None
    ) -> OperationOutcome:
        found = self.identities.resolve(self.identities.login(actor))
        assert found is not None
        return await self.host.invoke_scoped(
            OperationCall(operation, inputs, found, key)
        )

    def audit(self, operation: str) -> list[dict[str, Any]]:
        lines = (self.data / "audit.jsonl").read_text().splitlines()
        frames = [json.loads(line) for line in lines]
        return [f for f in frames if f["operation"] == operation]


async def save(call: OperationCall, context: Any, proceed: Any) -> OperationOutcome:
    """The action's hook: stores the definition write-once, then has the worker record it."""
    app = call.inputs["app"]
    await context.storage("definitions").write(
        f"apps/{app}.json", json.dumps(call.inputs["definition"]).encode()
    )
    return await proceed({"app": app})


@asynccontextmanager
async def served(
    tmp_path: Path, read: str, hook: Any = None
) -> AsyncGenerator[Served, None]:
    """A host with one action (`save`, whose hook stores a definition) and one read
    (`read`), answered by the fixture `<read>.mjs` or by the Python `hook`, over real local
    storage. Ana is a viewer; Ben is not."""
    declared = settings({read: {"authorization": VIEWERS}})
    files: dict[str, bytes] = {"capabilities.json": declared}
    pins: dict[str, str] = {}
    if hook is None:
        module = (FIXTURES / f"{read}.mjs").read_bytes()
        files[f"hooks/{read}.mjs"] = module
        pins[f"hooks/{read}.mjs"] = hashlib.sha256(module).hexdigest()
    extras = BundleCapabilities.read(files, pins)
    if hook is None:
        extras.check_reads(["save"])
    root = tmp_path / "root"
    root.mkdir()
    built = (
        extras.write_hooks(root, allow_ungated_network=UNGATED)
        if hook is None
        else {read: read_hook(hook)}
    )
    data = tmp_path / "data"
    stores = bundle_storage(data, extras.resources())
    await stores.create()
    operations = release_operations(["save"], {}, tuple(extras.reads))
    grants = {"save": None, **extras.reads}
    actors = {
        "ana": {"id": "ana", "name": "Ana", "roles": ["viewer"]},
        "ben": {"id": "ben", "name": "Ben", "roles": ["editor"]},
    }
    people = fixture_people(actors, [o.id for o in operations], grants)
    identities = LocalIdentities(people, max_sessions=8, ttl_seconds=60.0)
    observations = LocalObservations(data, ARTIFACT.id, timeout_ms=5_000)
    worker = Worker()
    host = _hooked_host(
        ARTIFACT,
        operations,
        identities,
        observations,
        worker,
        extras,
        {**built, "save": save},
        bindings([], stores.binding),
    )
    await stores.prepare()
    try:
        async with host:
            assert await host.admit(ARTIFACT)
            yield Served(host, identities, worker, data)
    finally:
        await stores.aclose()
        await observations.aclose()


@needs_node
async def test_a_read_hook_answers_with_a_definition_it_reads_from_storage(
    tmp_path: Path,
) -> None:
    async with served(tmp_path, "open_app") as app:
        stored = await app.call(
            "ana", "save", {"app": "app.trips", "definition": DEFINITION}, KEY
        )
        assert stored.status == "succeeded", stored
        outcome = await app.call("ana", "open_app", {"app": "app.trips"}, None)
        assert outcome.status == "succeeded", outcome
        assert outcome.result == {"definition": DEFINITION}
        missing = await app.call("ana", "open_app", {"app": "app.other"}, None)
        assert (missing.status, missing.code) == ("invalid", "unknown_app")
        assert app.worker.calls == ["save"]
        frames = app.audit("open_app")
        assert frames and all(frame["mutation"] is False for frame in frames)
        assert [f["status"] for f in frames] == [
            "started",
            "succeeded",
            "started",
            "invalid",
        ]


@needs_node
async def test_a_read_is_refused_to_an_identity_without_its_roles(
    tmp_path: Path,
) -> None:
    async with served(tmp_path, "open_app") as app:
        outcome = await app.call("ben", "open_app", {"app": "app.trips"}, None)
        assert (outcome.status, outcome.code) == ("denied", "denied")
        assert app.worker.calls == []


def test_fixture_identities_may_call_the_reads_their_roles_allow() -> None:
    actors = {
        "ana": {"id": "ana", "roles": ["viewer"]},
        "ben": {"id": "ben", "roles": ["editor"]},
    }
    grants: Grants = {"save": frozenset({"editor"}), "open_app": frozenset({"viewer"})}
    people = fixture_people(actors, ["snapshot", "save", "open_app"], grants)
    assert people["ana"]["operations"] == ["snapshot", "open_app"]
    assert people["ben"]["operations"] == ["snapshot", "save"]


@needs_node
async def test_proceed_in_a_read_runs_nothing(tmp_path: Path) -> None:
    async with served(tmp_path, "read_proceeds") as app:
        outcome = await app.call("ana", "read_proceeds", {}, None)
        assert (outcome.status, outcome.code) == ("invalid", NO_ACTION)
        assert app.worker.calls == []


@needs_node
async def test_a_read_hook_cannot_write(tmp_path: Path) -> None:
    async with served(tmp_path, "read_writes") as app:
        outcome = await app.call("ana", "read_writes", {"app": "app.trips"}, None)
        assert outcome.status == "succeeded", outcome
        assert outcome.result == {"refused": "denied"}
        stored = app.data / "storage" / "definitions"
        assert not [p for p in stored.rglob("*.json") if p.is_file()]


@needs_node
async def test_a_read_that_fails_after_proceed_is_unavailable_not_uncertain(
    tmp_path: Path,
) -> None:
    async with served(tmp_path, "read_fails") as app:
        outcome = await app.call("ana", "read_fails", {}, None)
        assert (outcome.status, outcome.code) == ("unavailable", "hook_failed")
        assert app.worker.calls == []


async def test_a_read_cannot_reach_jobs_or_return_uncertain(tmp_path: Path) -> None:
    seen: list[str] = []

    async def peek(call: OperationCall, context: Any, proceed: Any) -> OperationOutcome:
        try:
            context.jobs()
        except Exception as error:
            seen.append(getattr(error, "code", ""))
        return OperationOutcome("uncertain", call.key or "", {}, "fabricated")

    async with served(tmp_path, "peek", peek) as app:
        outcome = await app.call("ana", "peek", {}, None)
        assert outcome.status == "unavailable"
        assert seen == ["permission_denied"]


class Given:
    """A call's own context: every capability answers with its name."""

    def __init__(self, transport: Any = None) -> None:
        spec = parse_connections([
            {"id": "records", "host": "api.example.com", "methods": ["GET", "POST"]}
        ])
        caps = Caps(approved_hosts=frozenset({"api.example.com"}))
        self._egress = create_egress(spec, transport, caps)

    def egress(self) -> object:
        return self._egress

    def __getattr__(self, name: str) -> object:
        return lambda *_: name


async def test_a_read_reaches_only_the_capabilities_named_for_it() -> None:
    """Every capability a hook's context has, and one that does not exist yet."""
    context: Any = ReadContext(cast(Any, Given()))
    offered = {
        name
        for name in dir(InvocationContext)
        if not name.startswith("_") and name != "aclose"
    }
    assert {"notify", "models", "realtime", "batch_tables"} <= offered
    allowed = {"storage", "egress", "secrets", "directory"}
    assert (context.secrets(), context.directory()) == ("secrets", "directory")
    for name in {*offered, "umf"} - allowed:
        with pytest.raises((ReadRefused, JobsError)) as refused:
            getattr(context, name)()
        assert refused.value.code == "permission_denied", name


async def test_a_read_only_gets_from_a_connection() -> None:
    """The connection declares `POST` too. A read's `POST` is refused before it is sent."""
    sent: list[str] = []

    class Transport:
        async def send(self, *, method: str, **_: object) -> RawResponse:
            sent.append(method)
            return RawResponse(200, {}, b"{}")

    context = ReadContext(cast(Any, Given(Transport())))
    connection = context.egress().connection("records")
    assert (await connection.request("GET", "/items", query={"q": "a"})).status == 200
    for method in ("POST", "PUT", "PATCH", "DELETE", "get"):
        with pytest.raises(EgressError) as refused:
            await connection.request(method, "/items", json={})
        assert refused.value.code == "method_not_allowed"
    assert sent == ["GET"]
    with pytest.raises(EgressError) as unknown:
        context.egress().connection("other")
    assert unknown.value.code == "unknown_connection"


def test_reads_are_not_mutations_and_may_carry_audit_attributes() -> None:
    found = release_operations(["save"], {"open_app": (("app", "app"),)}, ("open_app",))
    assert found == (
        Operation("snapshot", False),
        Operation("save", True),
        Operation("open_app", False, attributes=(("app", "app"),)),
    )


def hooked(read: str, declared: object) -> BundleCapabilities:
    files = {"capabilities.json": settings(declared), f"hooks/{read}.mjs": b"x"}
    return BundleCapabilities.read(files, {f"hooks/{read}.mjs": "0" * 64})


@pytest.mark.parametrize(
    ("declared", "message"),
    [
        ({"open_app": {}}, "declares no authorization"),
        ({"open_app": None}, "declares no authorization"),
        ({"open_app": {"authorization": VIEWERS, "x": 1}}, "more than"),
        (
            {"open_app": {"authorization": {"kind": "policy", "profile": "p"}}},
            "must name the roles",
        ),
        (
            {"open_app": {"authorization": {"kind": "roles", "roles": []}}},
            "must name the roles",
        ),
        ({"open_app": {"authorization": {"kind": "other"}}}, "must name the roles"),
        (["open_app"], "invalid reads"),
    ],
)
def test_a_read_without_roles_refuses_start(declared: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        hooked("open_app", declared)


def test_a_read_without_a_hook_module_refuses_start() -> None:
    extras = BundleCapabilities.read(
        {"capabilities.json": settings({"open_app": {"authorization": VIEWERS}})}, {}
    )
    with pytest.raises(ValueError, match="no hook module"):
        extras.check_reads(["save"])


@pytest.mark.parametrize("name", ["save", "snapshot"])
def test_a_read_whose_id_is_taken_refuses_start(name: str) -> None:
    extras = hooked(name, {name: {"authorization": VIEWERS}})
    with pytest.raises(ValueError, match="id of another operation"):
        extras.check_reads(["save"])


def release(extra: dict[str, bytes]) -> dict[str, bytes]:
    """The members of a prepared release with one action, `save`, and `extra`."""
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [
            {
                "extensions": {
                    "umf.actions": {
                        "actions": [{"id": "save", "authorization": VIEWERS}]
                    }
                }
            }
        ],
    }).encode()
    prepared = json.dumps({
        "format": "umf.app.local-postgres/1",
        "sourceSha256": hashlib.sha256(source).hexdigest(),
        "operations": ["save"],
    }).encode()
    members = {"prepared.json": prepared, "worker.mjs": b"w", **extra}
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {
            "id": "example.app",
            "sha256": hashlib.sha256(source).hexdigest(),
            "path": "application.umf.json",
        },
        "prepared": {n: hashlib.sha256(d).hexdigest() for n, d in members.items()},
    }).encode()
    return {"manifest.json": manifest, "application.umf.json": source, **members}


def test_a_release_grants_its_reads_and_checks_their_hooks() -> None:
    declared = settings({"open_app": {"authorization": VIEWERS}})
    hook = (FIXTURES / "open_app.mjs").read_bytes()
    files = release({"capabilities.json": declared, "hooks/open_app.mjs": hook})
    _, _, _, extras, grants = _prepared(files)
    assert grants == {"save": frozenset({"viewer"}), "open_app": frozenset({"viewer"})}
    assert dict(extras.reads) == {"open_app": frozenset({"viewer"})}
    with pytest.raises(ValueError, match="no hook module"):
        _prepared(release({"capabilities.json": declared}))


def test_the_databricks_host_refuses_a_release_with_reads() -> None:
    from batten.hosting.local.artifacts import prepare_release

    declared = settings({"open_app": {"authorization": VIEWERS}})
    hook = (FIXTURES / "open_app.mjs").read_bytes()
    members = release({"capabilities.json": declared, "hooks/open_app.mjs": hook})
    raw = io.BytesIO()
    with ZipFile(raw, "w") as bundle:
        for name, content in members.items():
            bundle.writestr(name, content)
    with pytest.raises(ValueError, match="does not admit"):
        prepare_release(raw.getvalue())
