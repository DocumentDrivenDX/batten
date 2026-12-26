"""Build the SQL installation plan for an approved PostgreSQL release."""

import argparse
import hashlib
from pathlib import Path

from batten.hosting.databricks._preparation import compile_install_statements
from batten.hosting.local._bundle import read_application
from batten.hosting.local.artifacts import prepare_release
from batten.umf_postgres.local.install_plan import write_install_plan
from batten.umf_postgres.local.prepared import load_prepared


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
            _, command, *_ = prepare_release(stream.read(4 * 1024 * 1024 + 1))
    else:
        artifact, _, _ = read_application(args.bundle)
        command = load_prepared(args.prepared, args.prepared_sha256, artifact.digest)
    plan = write_install_plan(command, compile_install_statements(command))
    args.output.write_bytes(plan)
    print(hashlib.sha256(plan).hexdigest())


if __name__ == "__main__":
    main()
