"""Operator cleanup of uploads a crash or an expired token left open in a volume."""

from __future__ import annotations

import time
from pathlib import Path

from batten.databricks.volumes import FilesBounds, sweep
from batten.hosting.local.artifacts import ArgumentParser

from ._files import HttpFilesApi


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", required=True, help="https://<workspace host>")
    parser.add_argument("--token-file", required=True, help="the operator's token")
    parser.add_argument("--root", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    token = Path(args.token_file).read_text().strip()
    api = HttpFilesApi(
        args.host, lambda: {"Authorization": f"Bearer {token}"}, FilesBounds()
    )
    report = sweep(api, args.root, time.time(), dry_run=not args.apply)
    verb = "aborted" if args.apply else "would abort"
    print(f"{verb}: {report.aborted}; not yet expired: {report.waiting}")
    for name in report.failed:
        print(f"kept (could not abort): {name}")
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
