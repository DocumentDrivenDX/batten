"""Build the SQL installation plan for an approved guarded command."""

import argparse
import hashlib
from pathlib import Path

from batten.hosting.local._bundle import read_application
from batten.umf_postgres.local.install_plan import (
    compile_install_statements,
    write_install_plan,
)
from batten.umf_postgres.local.prepared import load_prepared


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prepared", type=Path, required=True)
    parser.add_argument("--prepared-sha256", required=True)
    args = parser.parse_args()
    artifact, _, _ = read_application(args.bundle)
    command = load_prepared(args.prepared, args.prepared_sha256, artifact.digest)
    plan = write_install_plan(command, compile_install_statements(command))
    args.output.write_bytes(plan)
    print(hashlib.sha256(plan).hexdigest())


if __name__ == "__main__":
    main()
