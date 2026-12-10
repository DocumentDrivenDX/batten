"""Build the SQL installation plan for an approved PostgreSQL release."""

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, cast

from batten.hosting.local._bundle import read_application
from batten.hosting.local.artifacts import prepare_release
from batten.umf_postgres.local.install_plan import write_install_plan
from batten.umf_postgres.local.prepared import PreparedCommand, load_prepared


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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prepared", type=Path)
    parser.add_argument("--prepared-sha256")
    args = parser.parse_args()
    if (args.prepared is None) != (args.prepared_sha256 is None):
        parser.error("supply both --prepared and --prepared-sha256")
    if args.prepared is None:
        with args.bundle.open("rb") as stream:
            _, command, _, _ = prepare_release(stream.read(4 * 1024 * 1024 + 1))
    else:
        artifact, _, _ = read_application(args.bundle)
        command = load_prepared(args.prepared, args.prepared_sha256, artifact.digest)
    plan = write_install_plan(command, compile_install_statements(command))
    args.output.write_bytes(plan)
    print(hashlib.sha256(plan).hexdigest())


if __name__ == "__main__":
    main()
