"""`node_hook`: a Python `Hook` whose body is an operator-admitted ES module run by Node."""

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
from ._wire import HookFailure, Limits

RUNNER = Path(__file__).with_name("runner.mjs")
SHA256 = re.compile(r"[0-9a-f]{64}")
_log = logging.getLogger("batten.nodehook")


@dataclass(frozen=True)
class NodeRun:
    """What one hook process did, for the operator's audit or diagnosis.

    `failure` names why the call failed (`exited`, `malformed`, `message_limit`,
    `count_limit`, `unknown_capability`, `second_proceed`, `invalid_outcome`,
    `unencodable`, `start_failed`, `cancelled`), or is None. `stderr` is a bounded excerpt.
    None of this is ever part of the call's outcome."""

    operation: str
    pid: int | None
    exit_code: int | None
    failure: str | None
    stderr: str
    stderr_truncated: bool


Observer = Callable[[NodeRun], None]


class NodeHook:
    """A `Hook`: one Node process per call, reaching capabilities only through the host.

    Nothing in `with_hooks`, `compose` or the hosts knows it is not a Python hook. The
    process gets the call, never the scope; each capability message is dispatched to the
    context bound to the call's scope. When the host's timeout cancels the call, the
    process is killed and its directory removed."""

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
        finally:
            ended = await process.close() if process is not None else None
            self._report(call.operation, failure, ended)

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
            self._observe(run)
        else:
            level = logging.WARNING if failure else logging.DEBUG
            _log.log(
                level,
                "node hook %s ended: %s%s",
                operation,
                failure or "done",
                f"\n{run.stderr}" if failure and run.stderr else "",
            )


def node_hook(
    module: Path,
    sha256: str,
    *,
    node: str | None = None,
    max_message_bytes: int = 1_048_576,
    max_messages: int = 1_000,
    max_stderr_bytes: int = 16_384,
    observe: Observer | None = None,
) -> NodeHook:
    """Admit `module` by its SHA-256 and return the hook that runs it.

    The bytes are read once here and checked against `sha256`; a mismatch raises
    ValueError, so a host built with this hook refuses to start rather than run unverified
    code. Each call runs exactly those bytes. `node` is a path or a name on PATH (default
    `node`); a missing Node, or one older than 20, also raises ValueError. `observe`
    receives a `NodeRun` after every call (default: the `batten.nodehook` logger)."""
    if SHA256.fullmatch(sha256.lower()) is None:
        raise ValueError("sha256 must be 64 hexadecimal characters")
    data = module.read_bytes()
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), sha256.lower()):
        raise ValueError("hook module does not match its admitted sha256")
    limits = Limits(max_message_bytes, max_messages, max_stderr_bytes)
    return NodeHook(data, RUNNER.read_bytes(), locate(node), limits, observe)
