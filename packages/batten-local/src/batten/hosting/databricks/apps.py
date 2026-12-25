from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from runpy import run_module, run_path

from ._platforms import APPS_PLATFORM, start_as


def run(main: Callable[[], object]) -> None:
    start_as(APPS_PLATFORM)
    main()


def launch(argv: list[str]) -> None:
    if not argv:
        raise SystemExit(
            "usage: python -P -m batten.hosting.databricks.apps TARGET [ARGUMENT ...]"
        )
    start_as(APPS_PLATFORM)
    sys.argv = argv
    if argv[0].endswith(".py") or Path(argv[0]).is_file():
        run_path(argv[0], run_name="__main__")
    else:
        run_module(argv[0], run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    launch(sys.argv[1:])


__all__ = ["launch", "run"]
