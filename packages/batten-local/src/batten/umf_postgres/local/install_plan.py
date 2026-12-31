import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from .prepared import PreparedCommand

_MAX_BYTES = 4 * 1024 * 1024


def _pins(command: PreparedCommand) -> dict[str, object]:
    return {
        "format": "batten.postgres-install/1",
        "bundleManifestSha256": command.digest,
        "sourceSha256": command.value["sourceSha256"],
    }


def compile_install_statements(command: PreparedCommand) -> list[str]:
    from umf_codegen import compile_table_deployment

    physical = command.value.get("physical")
    if not isinstance(physical, dict):
        raise ValueError("prepared command has no physical PostgreSQL model")
    compiled = compile_table_deployment(
        json.dumps(physical),
        configuration={
            "module": physical["modules"][0]["id"],
            "schema": "app_data",
            "ownerRole": "batten_guard_owner",
            "personRole": "batten_guard_runner",
            "batchRole": "batten_guard_batch",
            "groupRoles": {},
        },
    )
    if compiled["status"] != "compiled":
        raise ValueError("UMF physical deployment compilation refused")
    bundle = cast(dict[str, Any], compiled["bundle"])
    return [step["sql"] for step in bundle["steps"]]


def write_install_plan(command: PreparedCommand, statements: Sequence[str]) -> bytes:
    return (
        json.dumps({**_pins(command), "statements": list(statements)}, sort_keys=True)
        + "\n"
    ).encode()


def read_install_plan(command: PreparedCommand, raw: bytes) -> tuple[str, ...]:
    value = json.loads(raw, object_pairs_hook=_unique)
    pins = _pins(command)
    if not isinstance(value, dict) or value.keys() != {*pins, "statements"}:
        raise ValueError("unsupported prepared PostgreSQL install plan")
    if any(value[key] != pin for key, pin in pins.items()):
        raise ValueError("prepared PostgreSQL install plan pins differ")
    statements = value["statements"]
    if (
        not isinstance(statements, list)
        or not statements
        or any(type(sql) is not str or not sql or "\x00" in sql for sql in statements)
    ):
        raise ValueError("prepared PostgreSQL install statements differ")
    return tuple(cast(list[str], statements))


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate PostgreSQL install plan member")
        values[key] = value
    return values


def load_install_plan(
    command: PreparedCommand, path: Path, expected_sha256: str
) -> tuple[str, ...]:
    with path.open("rb") as stream:
        raw = stream.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("trusted PostgreSQL install plan digest differs")
    return read_install_plan(command, raw)


__all__ = [
    "compile_install_statements",
    "load_install_plan",
    "read_install_plan",
    "write_install_plan",
]
