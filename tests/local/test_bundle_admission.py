from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest
from batten.contracts import ArtifactRef, OperationCall, OperationOutcome
from batten.hosting.local import _app_cli
from batten.hosting.local._app_cli import _run
from batten.hosting.local._bundle_capabilities import BundleCapabilities, BundleStorage
from batten.hosting.local._cli import _run as run_cli
from batten.umf_postgres.local.hosted_engine import Unbound
from batten.umf_postgres.local.prepared import PreparedCommand
from test_bundle_capabilities import NOTES

ARTIFACT = ArtifactRef("app", "digest")


def command() -> PreparedCommand:
    return PreparedCommand(
        "d" * 64,
        {"operations": ["save"], "actors": [{"id": "ana", "name": "Ana", "roles": []}]},
    )


class Provider:
    admitted: list[str]

    def __init__(self, data: Path, *_: object) -> None:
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
    monkeypatch.setattr(_app_cli, "AppEnginePostgres", Provider)
    monkeypatch.setattr(_app_cli, "installation_sql", lambda *_: ("SELECT 1",))
    return calls


def namespace(**given: Any) -> argparse.Namespace:
    values: dict[str, Any] = dict(
        port=8999,
        init=False,
        readmit=False,
        shared=False,
        operation=None,
        actor=None,
        inputs="{}",
        key=None,
        phase="invoke",
        max_request_bytes=None,
        prepared=None,
        prepared_sha256=None,
        postgres_install=None,
        postgres_install_sha256=None,
        issued_at=None,
        cursor=None,
        data=None,
        mcp_catalog=None,
    )
    return argparse.Namespace(**{**values, **given})


def extras() -> BundleCapabilities:
    return BundleCapabilities.read({"capabilities.json": json.dumps(NOTES).encode()})


async def start(
    tmp_path: Path, args: argparse.Namespace, release: BundleCapabilities
) -> int:
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    return await _run(
        args,
        ARTIFACT,
        command(),
        tmp_path / "data",
        root,
        release,
        {"save": None},
        Unbound(),
    )


async def test_a_store_that_cannot_be_finished_is_removed_so_init_can_run_again(
    tmp_path: Path, admitted: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: BundleStorage) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(BundleStorage, "create", broken)
    with pytest.raises(OSError, match="disk full"):
        await start(tmp_path, namespace(init=True), extras())
    assert admitted == ["initialize"] and not (tmp_path / "data").exists()


async def test_an_ordinary_start_refuses_a_missing_storage_root(
    tmp_path: Path, admitted: list[str]
) -> None:
    (tmp_path / "data").mkdir()
    with pytest.raises(ValueError, match="storage for notes is missing"):
        await start(tmp_path, namespace(), extras())
    assert admitted == []


async def test_an_app_only_option_is_refused_on_a_plain_bundle(tmp_path: Path) -> None:
    from test_app_bundle import bundle

    path = tmp_path / "plain.bab"
    bundle(path)
    with pytest.raises(ValueError, match="only to a bundle with a prepared app"):
        await run_cli(namespace(bundle=path, max_request_bytes=65_536))
    with pytest.raises(ValueError, match="only to a bundle with a prepared app"):
        await run_cli(namespace(bundle=path, readmit=True))
