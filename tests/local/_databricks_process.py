"""Child process for the Databricks shutdown test: one host in a process of its own.

Arguments: the mode, the directory of the release, the cluster's administrator conninfo, the
database, the audit directory and the port, then, for `command`, the command's own arguments.
The modes:

- `embedded`: an application that embeds the host, served by `EmbeddedHost.serve`;
- `standalone`: `create_app` with an operator's bindings, served by `serve`;
- `command`: `python -m batten.hosting.databricks`, which takes no bindings.

The worker and the serving endpoint are fabricated, and the endpoint never answers."""

from __future__ import annotations

import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx2 as httpx
from _databricks_place import Endpoint, Place, Worker, embedding
from batten.hosting.databricks import __main__ as command
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks._server import serve
from batten.umf_postgres.hosted import HostedConnection
from pgsupport import PgServer


class Silent(Endpoint):
    def __init__(self) -> None:
        super().__init__()
        self.gate.clear()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        print("turn running", flush=True)
        return await super().handle_async_request(request)


def main(
    mode: str, path: str, admin: str, database: str, audit: str, port: str
) -> None:
    place = Place(Path(path), PgServer(admin), database)
    place.endpoint = Silent()
    if mode == "embedded":
        host = place.embedded(Path(audit))
        host.serve(embedding(host))
    elif mode == "standalone":
        app = place.standalone(Path(audit))
        serve(app, int(port), app.state.drain)
    else:
        hosted = HostedConnection(place.conninfo)
        with (
            patch.object(command, "connection_for", lambda *_, **__: hosted),
            patch.object(sys, "argv", ["batten-databricks", *sys.argv[7:]]),
        ):
            command.main()


if __name__ == "__main__":
    root = Path(sys.argv[5]) / "stage"

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Worker, Path]]:
        root.mkdir(parents=True)
        yield Worker(), root

    with (
        patch.object(_deployment, "version", lambda _name: "0.1.0"),
        patch.object(_serving, "stage", stage),
    ):
        main(*sys.argv[1:7])
