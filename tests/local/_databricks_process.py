from __future__ import annotations

import base64
import os
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx2 as httpx
from _databricks_place import SETTINGS, Endpoint, Place, Worker, embedding
from _release import MATERIAL
from batten.hosting.databricks import __main__ as command
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks._server import serve
from batten.testing import FakeWorkspace
from batten.umf_postgres.hosted import HostedConnection
from pgsupport import PgServer
from test_databricks_embedded import KEY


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
    os.environ["BATTEN_LEDGER_KEY"] = base64.urlsafe_b64encode(KEY).decode()
    os.environ["BATTEN_HOST_MATERIAL"] = base64.urlsafe_b64encode(MATERIAL).decode()
    with FakeWorkspace() as workspace:
        place = Place(Path(path), PgServer(admin), database, SETTINGS, workspace)
        place.endpoint = Silent()
        run(place, mode, audit, port)


def run(place: Place, mode: str, audit: str, port: str) -> None:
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
    def stage(*_: object, **__: object) -> Generator[tuple[Worker, Path]]:
        root.mkdir(parents=True)
        yield Worker(), root

    with (
        patch.object(_deployment, "installed", _deployment.locked),
        patch.object(_serving, "stage_tables", stage),
        patch.object(_serving, "check_execution", lambda *_: None),
    ):
        main(*sys.argv[1:7])
