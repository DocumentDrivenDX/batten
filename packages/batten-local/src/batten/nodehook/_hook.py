from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from batten.capabilities import Context, Proceed
from batten.contracts import OperationCall, OperationOutcome

from ._node import NodeCommand, locate
from ._process import Ended, NodeProcess
from ._session import Progress, converse
from ._wire import HookFailure, Limits, Oversize, encode, start

RUNNER = Path(__file__).with_name("runner.mjs")
SHA256 = re.compile(r"[0-9a-f]{64}")
_log = logging.getLogger("batten.nodehook")


@dataclass(frozen=True)
class NodeRun:
    operation: str
    pid: int | None
    exit_code: int | None
    failure: str | None
    stderr: str
    stderr_truncated: bool


Observer = Callable[[NodeRun], None]


class NodeHook:
    def __init__(
        self,
        module: bytes,
        runner: bytes,
        node: NodeCommand,
        limits: Limits,
        observe: Observer | None = None,
    ) -> None:
        self._module, self._runner, self._node = module, runner, node
        self._limits, self._observe = limits, observe

    async def __call__(
        self, call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        if not self._start_fits(call):
            self._report(call.operation, "inputs_too_large", None)
            return OperationOutcome("invalid", call.key or "", {}, "inputs_too_large")
        progress = Progress()
        process: NodeProcess | None = None
        failure: str | None = None
        try:
            process = await NodeProcess.start(
                self._node, self._runner, self._module, self._limits
            )
            return await converse(
                process, call, context, proceed, progress, self._limits
            )
        except HookFailure as error:
            failure = error.reason
            return progress.failed(call)
        except asyncio.CancelledError:
            failure = "cancelled"
            raise
        except Exception as error:
            failure = f"internal:{type(error).__name__}"
            return progress.failed(call)
        finally:
            ended = None
            try:
                if process is not None:
                    ended = await process.close()
            finally:
                self._report(call.operation, failure, ended)

    def _start_fits(self, call: OperationCall) -> bool:
        try:
            encode(start(call), self._limits.message_bytes)
        except Oversize:
            return False
        except HookFailure:
            return True
        return True

    def _report(self, operation: str, failure: str | None, ended: Ended | None) -> None:
        run = NodeRun(
            operation,
            ended.pid if ended else None,
            ended.exit_code if ended else None,
            failure,
            ended.stderr.decode(errors="replace") if ended else "",
            ended.stderr_truncated if ended else False,
        )
        if self._observe is not None:
            try:
                self._observe(run)
            except Exception as error:
                _log.warning("node hook observer raised %s", type(error).__name__)
        else:
            level = logging.WARNING if failure else logging.DEBUG
            _log.log(level, "node hook %s ended: %s", operation, failure or "done")


def node_hook(
    module: Path,
    sha256: str,
    *,
    node: str | None = None,
    max_message_bytes: int = 1_048_576,
    max_messages: int = 1_000,
    max_stderr_bytes: int = 16_384,
    observe: Observer | None = None,
    allow_ungated_network: bool = False,
) -> NodeHook:
    if SHA256.fullmatch(sha256.lower()) is None:
        raise ValueError("sha256 must be 64 hexadecimal characters")
    data = module.read_bytes()
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), sha256.lower()):
        raise ValueError("hook module does not match its admitted sha256")
    limits = Limits(max_message_bytes, max_messages, max_stderr_bytes)
    command = locate(node, allow_ungated_network=allow_ungated_network)
    if not command.gates_network:
        _log.warning(
            "node hook runs on Node %d.%d.%d, which does not gate the network: egress "
            "allowlists are not enforced at the process boundary",
            *command.version,
        )
    return NodeHook(data, RUNNER.read_bytes(), command, limits, observe)
