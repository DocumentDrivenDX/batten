from __future__ import annotations

import json
from pathlib import Path
from subprocess import SubprocessError, run
from typing import Any

import psycopg
from batten.contracts import OperationCall
from batten.nodehook import locate

from . import _snapshot
from ._app_store import MULTI_FORMAT as MULTI_FORMAT
from ._app_store import AppPostgres
from ._effects import Reply, parse_reply
from ._outcome import FAILURES
from .prepared import PreparedCommand


class AppWorkerPostgres(AppPostgres):
    failures = (*FAILURES, SubprocessError)

    def __init__(
        self,
        data: Path,
        command: PreparedCommand,
        worker: Path,
        source: Path,
        *,
        allow_ungated_network: bool = False,
    ) -> None:
        super().__init__(data, command)
        self.worker = worker.resolve()
        self.source = source.resolve()
        self.node = locate(None, allow_ungated_network=allow_ungated_network)

    def _argv(self) -> list[str]:
        reads = [f"--allow-fs-read={path}" for path in (self.worker, self.source)]
        if any("," in read[len("--allow-fs-read=") :] for read in reads):
            raise ValueError("prepared worker path contains a comma")
        return [self.node.executable, "--permission", *reads, str(self.worker)]

    def _evaluate(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> Reply:
        inputs = _snapshot.payload(
            connection,
            self.records.values(),
            {
                **self._identity_input(call),
                "operation": call.operation,
                "inputs": dict(call.inputs),
            },
        )
        child = run(
            [*self._argv(), str(self.source)],
            input=inputs,
            capture_output=True,
            check=True,
            timeout=20,
            env={},
            cwd=self.worker.parent,
        )
        if len(child.stdout) > _snapshot.MAX_MESSAGE:
            raise ValueError("prepared worker result exceeds limit")
        return parse_reply(
            json.loads(child.stdout),
            self.records,
            multi=self.multi,
            channels=self.channels,
            snapshot=call.operation in self.queries,
        )


__all__ = ["AppWorkerPostgres"]
