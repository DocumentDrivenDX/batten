"""Operator cleanup of uploads a crash or an expired token left open in a volume.

    uv run python -m batten.hosting.databricks._sweep --host https://<workspace> \\
        --token-file <file> --root /Volumes/<catalog>/<schema>/<volume>/<dir>            # report only
    ... --apply                                                      # abort and forget

The application never does this: background jobs and staging cleanup have no signed-in person
and so no credential under the default per-person mode. Run it as a principal that may abort the
sessions in question (the person who started one, or a workspace administrator). A record the
credential cannot abort is kept and reported by journal name; nothing is reported by object key."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from batten.databricks.volumes import FilesBounds, sweep

from ._files import HttpFilesApi


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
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
