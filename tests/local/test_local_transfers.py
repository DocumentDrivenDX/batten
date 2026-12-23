"""A transfer on the local host over a real socket: `LocalApplication.transfers` mounts the
route beside the application's API. No PostgreSQL: a hook answers both operations."""

from __future__ import annotations

from dataclasses import fields, replace
from pathlib import Path

import httpx2 as httpx
from _stream import free_port, serving
from approval_desk.cli import application
from batten.asgi import Transfers
from batten.capabilities import Context, Proceed, StorageBindingConfig
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.storage import Limits
from batten.storage.local import create_store, initialize

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
SETTINGS = {
    "storage": [
        {
            "resource": "attachments",
            "interface": "batten.storage.objects/1",
            "operations": ["read", "write"],
            "features": ["create_only"],
            "concurrency_domain": "adapter_managed",
        }
    ]
}
BODY = b"fabricated,figures\n" * 20_000


class NoTables:
    async def prepare(self) -> None: ...
    async def invoke(self, call: OperationCall) -> OperationOutcome:
        return OperationOutcome("unavailable", "", {})

    async def aclose(self) -> None: ...


def limits() -> Limits:
    values = {field.name: 1 << 20 for field in fields(Limits)}
    values.update(max_chunk_bytes=1 << 16, max_active_transfers=4, max_depth=8)
    return Limits(**values)


async def test_the_local_host_serves_both_directions(tmp_path: Path) -> None:
    transfers = Transfers()

    async def submit(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        token = await transfers.upload(
            call,
            resource="attachments",
            key="figures",
            size_bytes=len(BODY),
            media_type="text/csv",
        )
        return OperationOutcome("succeeded", "", {"token": token})

    async def get(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        token = await transfers.download(
            call,
            resource="attachments",
            key="figures",
            media_type="text/csv",
            filename="figures.csv",
        )
        return OperationOutcome("succeeded", "", {"token": token})

    assets, data = tmp_path / "assets", tmp_path / "data"
    assets.mkdir()
    data.mkdir()
    (assets / "index.html").write_text("<h1>app</h1>")
    (assets / "thumbnail.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    await initialize(tmp_path / "objects")
    store = create_store(tmp_path / "objects", limits())
    await store.prepare()
    base = replace(
        application(MODEL, assets),
        capability_settings=SETTINGS,
        storage=StorageBindingConfig({"attachments": store}),
        execution=lambda tables, subjects: NoTables(),
        hooks={"submit": submit, "get": get},
        transfers=transfers,
        graphql=None,
    )
    port = free_port()
    local = LocalRuntime(base, LocalSettings(data, port, 4, 60.0, 16384, 16, 600.0))
    origin = f"http://127.0.0.1:{port}"
    async with (
        serving(local.asgi(), port),
        httpx.AsyncClient(
            base_url=f"{origin}/apps/approval-desk/api/", headers={"origin": origin}
        ) as client,
    ):
        assert (
            await client.post("local-session", json={"actor": "alex"})
        ).status_code == 200

        async def token(operation: str) -> dict[str, str]:
            reply = await client.post(f"operations/{operation}", json={"inputs": {}})
            return {"x-batten-transfer": reply.json()["result"]["token"]}

        sent = await client.put(
            "transfers",
            content=BODY,
            headers={**await token("submit"), "content-type": "text/csv"},
        )
        assert sent.status_code == 200, sent.text
        ticket = await token("get")
        got = await client.post("transfers", headers=ticket)
        assert (got.status_code, got.content) == (200, BODY)
        assert got.headers["content-type"] == "text/csv"
        again = await client.post("transfers", headers=ticket)
        assert again.status_code == 403
    await store.aclose()
    log = (data / "audit.jsonl").read_text()
    assert '"transfer:submit"' in log and '"transfer:get"' in log
    assert ticket["x-batten-transfer"] not in log
