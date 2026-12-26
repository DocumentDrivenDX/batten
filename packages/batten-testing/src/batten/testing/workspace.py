"""Serve the fake workspace in a process of its own: `python -m batten.testing.workspace
up --state DIR` writes `DIR/address.json`, `DIR/ca.pem` and `DIR/pid`, and serves until
`down --state DIR` or a signal."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import threading
from pathlib import Path

from ._workspace import FakeWorkspace

__all__ = ["main"]


def up(state: Path, principals: list[str]) -> None:
    state.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    with FakeWorkspace() as workspace:
        secrets = {name: workspace.add_principal(name) for name in principals}
        shutil.copyfile(workspace.ca_file, state / "ca.pem")
        (state / "address.json").write_text(
            json.dumps({
                "url": workspace.url,
                "host": workspace.host,
                "ca": str(state / "ca.pem"),
                "principals": secrets,
            })
        )
        (state / "pid").write_text(str(os.getpid()))
        stop.wait()


def down(state: Path) -> None:
    os.kill(int((state / "pid").read_text()), signal.SIGTERM)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("up", "down"))
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--principal", action="append", default=[])
    args = parser.parse_args(argv)
    if args.command == "up":
        up(args.state, args.principal)
    else:
        down(args.state)


if __name__ == "__main__":
    main()
