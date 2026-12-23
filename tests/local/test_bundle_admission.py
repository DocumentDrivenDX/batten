"""`batten run` on a bundled app: a release is checked before the store is admitted to it."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from batten.contracts import ArtifactRef, OperationCall, OperationOutcome
from batten.hosting.local import _app_cli
from batten.hosting.local._app_cli import _run
from batten.hosting.local._bundle_capabilities import BundleCapabilities, BundleStorage
from batten.hosting.local._cli import _run as run_cli
from batten.umf_postgres.local.prepared import PreparedCommand
from test_bundle_hooks import FIXTURES, NOTES, UNGATED, needs_node

ARTIFACT = ArtifactRef("app", "digest")
MODULE = (FIXTURES / "save.mjs").read_bytes()
DIGEST = hashlib.sha256(MODULE).hexdigest()


def command() -> PreparedCommand:
    return PreparedCommand(
        "d" * 64,
        {"operations": ["save"], "actors": [{"id": "ana", "name": "Ana", "roles": []}]},
    )


class Provider:
    """Stands in for the PostgreSQL worker: records admission, answers every call."""

    admitted: list[str]

    def __init__(
        self, data: Path, *_: object, allow_ungated_network: bool = False
    ) -> None:
        self.data = data

    async def initialize(self, *, ddl: tuple[str, ...]) -> None:
        assert ddl
        self.admitted.append("initialize")
        self.data.mkdir(parents=True)
        (self.data / "prepared.sha256").write_text("new")

    async def readmit(self, *, ddl: tuple[str, ...]) -> None:
        assert ddl
        self.admitted.append("readmit")
        (self.data / "prepared.sha256").write_text("new")

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        return OperationOutcome("succeeded", call.key or "", {"status": "applied"})

    async def aclose(self) -> None:
        return None


@pytest.fixture
def admitted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    Provider.admitted = calls
    monkeypatch.setattr(_app_cli, "AppWorkerPostgres", Provider)
    monkeypatch.setattr(_app_cli, "installation_sql", lambda *_: ("SELECT 1",))
    return calls


def namespace(**given: Any) -> argparse.Namespace:
    values: dict[str, Any] = dict(
        port=8999,
        init=False,
        readmit=False,
        shared=False,
        profile=None,
        operation=None,
        actor=None,
        inputs="{}",
        key=None,
        phase="invoke",
        allow_ungated_network=UNGATED,
        max_request_bytes=None,
        prepared=None,
        prepared_sha256=None,
        postgres_install=None,
        postgres_install_sha256=None,
        issued_at=None,
        cursor=None,
        data=None,
    )
    return argparse.Namespace(**{**values, **given})


def extras(operation: str = "save", *, storage: bool = True) -> BundleCapabilities:
    name = f"hooks/{operation}.mjs"
    files = {name: MODULE}
    if storage:
        files["capabilities.json"] = json.dumps(NOTES).encode()
    return BundleCapabilities.read(files, {name: DIGEST})


async def start(
    tmp_path: Path, args: argparse.Namespace, release: BundleCapabilities
) -> int:
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    hooks = release.write_hooks(root, allow_ungated_network=UNGATED)
    return await _run(
        args,
        ARTIFACT,
        command(),
        tmp_path / "data",
        root,
        release,
        hooks,
        {"save": None},
    )


@needs_node
async def test_a_refused_release_leaves_no_store_on_init(
    tmp_path: Path, admitted: list[str]
) -> None:
    with pytest.raises(ValueError, match="does not admit"):
        await start(tmp_path, namespace(init=True), extras("undeclared"))
    assert admitted == [] and not (tmp_path / "data").exists()


@needs_node
async def test_a_refused_release_leaves_prepared_sha256_on_readmit(
    tmp_path: Path, admitted: list[str]
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "prepared.sha256").write_text("old")
    with pytest.raises(ValueError, match="does not admit"):
        await start(tmp_path, namespace(readmit=True), extras("undeclared"))
    assert admitted == [] and (data / "prepared.sha256").read_text() == "old"


@needs_node
async def test_a_store_that_cannot_be_finished_is_removed_so_init_can_run_again(
    tmp_path: Path, admitted: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: BundleStorage) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(BundleStorage, "create", broken)
    with pytest.raises(OSError, match="disk full"):
        await start(tmp_path, namespace(init=True), extras())
    assert admitted == ["initialize"] and not (tmp_path / "data").exists()


@needs_node
async def test_an_ordinary_start_refuses_a_missing_storage_root(
    tmp_path: Path, admitted: list[str]
) -> None:
    (tmp_path / "data").mkdir()
    with pytest.raises(ValueError, match="storage for notes is missing"):
        await start(tmp_path, namespace(), extras())
    assert admitted == []


class Server:
    """Records how the HTTP app was built; serves nothing."""

    configs: list[Any] = []

    def __init__(self, config: Any) -> None:
        self.configs.append(config)

    async def serve(self) -> None:
        return None


@needs_node
@pytest.mark.parametrize("hooked", [True, False])
async def test_the_http_route_is_scoped_exactly_when_the_app_has_hooks(
    tmp_path: Path,
    admitted: list[str],
    monkeypatch: pytest.MonkeyPatch,
    hooked: bool,
) -> None:
    seen: list[dict[str, Any]] = []

    def create_app(*args: Any, **kwargs: Any) -> object:
        seen.append(kwargs)
        return object()

    monkeypatch.setattr(_app_cli, "create_app", create_app)
    monkeypatch.setattr(_app_cli, "ReadyServer", lambda config: Server(config))
    release = extras() if hooked else BundleCapabilities({}, {})
    assert await start(tmp_path, namespace(init=True), release) == 0
    assert seen[0]["scoped"] is hooked
    assert seen[0]["max_body_bytes"] == 16_384


@needs_node
async def test_operation_runs_one_hooked_call_in_a_scope_of_its_own(
    tmp_path: Path, admitted: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    args = namespace(
        init=True,
        operation="save",
        actor="ana",
        key="0123456789abcdef0123456789abcdef",
        inputs=json.dumps({"id": "n1", "text": "hello"}),
    )
    assert await start(tmp_path, args, extras()) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["status"] == "succeeded"
    stored = tmp_path / "data" / "storage" / "notes"
    assert any(p.is_file() and p.read_bytes() == b"hello" for p in stored.rglob("*"))


@pytest.mark.parametrize(
    "option",
    [
        {"profile": [Path("p.json")]},
        {"allow_ungated_network": True},
        {"max_request_bytes": 65_536},
    ],
)
async def test_worker_only_options_are_refused_on_a_plain_bundle(
    tmp_path: Path, option: dict[str, Any]
) -> None:
    from test_app_bundle import bundle

    path = tmp_path / "plain.bab"
    bundle(path)
    with pytest.raises(ValueError, match="only to a bundle with a prepared worker"):
        await run_cli(namespace(bundle=path, **option))


async def test_worker_only_options_are_refused_with_prepared(tmp_path: Path) -> None:
    from test_app_bundle import bundle

    path = tmp_path / "plain.bab"
    bundle(path)
    with pytest.raises(ValueError, match="only to a bundle with a prepared worker"):
        await run_cli(
            namespace(bundle=path, prepared=tmp_path / "x", profile=[Path("p.json")])
        )
