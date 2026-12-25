"""The local host serves a bundle's operations as MCP tools on stdio, as the local person."""

from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path

import pytest
from batten.mcp import MCP_REVISION
from mcp import Client, StdioServerParameters
from mcp_support import CLIENT
from test_app_bundle import bundle

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]
MAIN = "import sys; from batten.hosting.local._cli import main; sys.argv[0] = 'batten'; main()"
OBJECT = {"type": "object"}
CATALOG = {
    "instructions": "Fabricated time entries.",
    "tools": [
        {
            "operation": "list_time",
            "description": "List your time entries.",
            "schema": {"type": "object", "additionalProperties": False},
        },
        {
            "operation": "log_time",
            "description": "Log time on a task.",
            "schema": {
                "type": "object",
                "properties": {"id": OBJECT, "task": OBJECT, "minutes": OBJECT},
                "required": ["id", "task", "minutes"],
                "additionalProperties": False,
            },
        },
    ],
}


def child_env() -> dict[str, str]:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    paths = config["tool"]["pytest"]["ini_options"]["pythonpath"]
    return {"PYTHONPATH": os.pathsep.join(str(ROOT / p) for p in paths)}


def parameters(*args: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-c", MAIN, "run", *args],
        env=child_env(),
    )


def test_a_catalog_is_refused_beside_a_single_operation_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from batten.hosting.local import _cli

    path = tmp_path / "t.bab"
    bundle(path)
    catalog = tmp_path / "catalog.json"
    catalog.write_text("{}")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "batten",
            "run",
            str(path),
            "--operation",
            "x",
            "--mcp-catalog",
            str(catalog),
        ],
    )
    with pytest.raises(SystemExit) as refused:
        _cli.main()
    assert refused.value.code == 1


async def test_a_client_lists_and_calls_the_bundles_operations_over_stdio(
    tmp_path: Path,
) -> None:
    path, catalog = tmp_path / "t.bab", tmp_path / "catalog.json"
    bundle(path)
    catalog.write_text(json.dumps(CATALOG))
    args = (str(path), "--data", str(tmp_path / "data"), "--init")
    async with Client(
        parameters(*args, "--mcp-catalog", str(catalog)), client_info=CLIENT
    ) as client:
        assert client.protocol_version == MCP_REVISION
        tools = [t.name for t in (await client.list_tools()).tools]
        logged = await client.call_tool(
            "log_time",
            {
                "id": {"string": "entry-1"},
                "task": {"string": "Planning"},
                "minutes": {"integerToken": "30"},
            },
        )
        listed = await client.call_tool("list_time", {})
    assert tools == ["list_time", "log_time"]
    assert logged.is_error is False, logged
    assert listed.structured_content is not None
    assert [r["id"] for r in listed.structured_content["rows"]] == ["entry-1"]
