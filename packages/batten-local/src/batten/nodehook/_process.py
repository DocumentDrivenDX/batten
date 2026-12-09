"""One Node process in a fresh directory that holds exactly the admitted bytes."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import tempfile
from asyncio.subprocess import PIPE, Process
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ._node import MODULE, RUNNER, NodeCommand
from ._wire import HookFailure, Limits, Message, decode, encode


@dataclass(frozen=True)
class Ended:
    pid: int | None
    exit_code: int | None
    stderr: bytes
    stderr_truncated: bool


async def _drain(stream: asyncio.StreamReader, limit: int) -> tuple[bytes, bool]:
    """Keep the first `limit` bytes of stderr and discard the rest, so the pipe never fills."""
    kept = bytearray()
    truncated = False
    while chunk := await stream.read(65536):
        room = limit - len(kept)
        truncated = truncated or len(chunk) > room
        kept += chunk[: max(room, 0)]
    return bytes(kept), truncated


def _directory(runner: bytes, module: bytes) -> Path:
    directory = Path(os.path.realpath(tempfile.mkdtemp(prefix="batten-hook-")))
    for name, data in ((RUNNER, runner), (MODULE, module)):
        path = directory / name
        path.write_bytes(data)
        path.chmod(0o400)
    return directory


class NodeProcess:
    def __init__(
        self,
        directory: Path,
        process: Process,
        limits: Limits,
        stderr: asyncio.Task[tuple[bytes, bool]],
    ) -> None:
        self._directory, self._process, self._limits = directory, process, limits
        self._stderr = stderr
        self._received = 0

    @classmethod
    async def start(
        cls, node: NodeCommand, runner: bytes, module: bytes, limits: Limits
    ) -> NodeProcess:
        """Write the files and start Node with an empty environment in that directory."""
        directory = None
        try:
            directory = _directory(runner, module)
            process = await asyncio.create_subprocess_exec(
                *node.argv(directory),
                stdin=PIPE,
                stdout=PIPE,
                stderr=PIPE,
                env={},
                cwd=directory,
                limit=limits.message_bytes,
            )
        except BaseException as error:
            if directory is not None:
                shutil.rmtree(directory, ignore_errors=True)
            if isinstance(error, OSError):
                raise HookFailure("start_failed") from None
            raise
        assert process.stderr is not None
        stderr = asyncio.ensure_future(_drain(process.stderr, limits.stderr_bytes))
        return cls(directory, process, limits, stderr)

    @property
    def pid(self) -> int:
        return self._process.pid

    async def send(self, message: Mapping[str, object]) -> None:
        stdin = self._process.stdin
        assert stdin is not None
        stdin.write(encode(message, self._limits.message_bytes))
        try:
            await stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            raise HookFailure("exited") from None

    async def receive(self) -> Message:
        """The next message from the hook, within the per-call count and size bounds."""
        self._received += 1
        if self._received > self._limits.messages:
            raise HookFailure("count_limit")
        stdout = self._process.stdout
        assert stdout is not None
        try:
            line = await stdout.readline()
        except ValueError:
            raise HookFailure("message_limit") from None
        if len(line) > self._limits.message_bytes:
            raise HookFailure("message_limit")
        if not line.endswith(b"\n"):
            raise HookFailure("exited")
        return decode(line)

    async def close(self) -> Ended:
        """Kill the process if it still runs, reap it, and always remove the directory."""
        try:
            if self._process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._process.kill()
            if self._process.stdin is not None:
                self._process.stdin.close()
            code = await self._process.wait()
            stderr, truncated = await self._stderr
            return Ended(self._process.pid, code, stderr, truncated)
        finally:
            if not self._stderr.done():
                self._stderr.cancel()
            shutil.rmtree(self._directory, ignore_errors=True)
