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


async def _line(stream: asyncio.StreamReader) -> tuple[bytes | None, str]:
    """One message line and "", or the line (or None at the end) and why it is unusable."""
    try:
        line = await stream.readline()
    except ValueError:
        return b"", "message_limit"
    except OSError:
        return None, "exited"
    if not line:
        return None, "exited"
    return line, "" if line.endswith(b"\n") else "exited"


class _Inbox:
    """Everything the hook writes to stdout, read as it arrives and held for `receive`.

    Reading never waits for the host's own writes. If it did, a hook sending several large
    capability calls at once could fill the stdout pipe while the host blocked writing a
    reply to a hook that had stopped reading, and only the deadline would end it. The
    bounds are on the count and on the bytes held, and past either the process fails."""

    def __init__(self, limits: Limits) -> None:
        self.items: asyncio.Queue[bytes | HookFailure] = asyncio.Queue()
        self.held = 0
        self._limits = limits

    async def pump(self, stream: asyncio.StreamReader) -> None:
        count = 0
        failed = False
        while True:
            line, reason = await _line(stream)
            if line is None:
                if not failed:
                    self.items.put_nowait(HookFailure(reason))
                return
            if failed:
                continue  # discard until the process is killed; keep the pipe empty
            count += 1
            self.held += len(line)
            reason = self._refuse(count, line) if reason == "" else reason
            if reason == "":
                self.items.put_nowait(line)
            else:
                self.items.put_nowait(HookFailure(reason))
                failed = True

    def _refuse(self, count: int, line: bytes) -> str:
        if count > self._limits.messages:
            return "count_limit"
        if len(line) > self._limits.message_bytes:
            return "message_limit"
        if self.held > _HELD * self._limits.message_bytes:
            return "message_limit"
        return ""

    async def take(self) -> bytes:
        item = await self.items.get()
        if isinstance(item, HookFailure):
            raise item
        self.held -= len(item)
        return item


_HELD = 8  # messages' worth of bytes held for the consumer at most


def _directory(runner: bytes, module: bytes) -> Path:
    directory = Path(os.path.realpath(tempfile.mkdtemp(prefix="batten-hook-")))
    for name, data in ((RUNNER, runner), (MODULE, module)):
        path = directory / name
        path.write_bytes(data)
        path.chmod(0o400)
    return directory


async def _make_directory(runner: bytes, module: bytes) -> Path:
    """`_directory` on a worker thread; one made just as the caller is cancelled is removed."""
    work = asyncio.ensure_future(asyncio.to_thread(_directory, runner, module))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        work.add_done_callback(
            lambda done: (
                None
                if done.cancelled() or done.exception() is not None
                else shutil.rmtree(done.result(), ignore_errors=True)
            )
        )
        raise


class NodeProcess:
    def __init__(
        self,
        directory: Path,
        process: Process,
        limits: Limits,
        stderr: asyncio.Task[tuple[bytes, bool]],
        inbox: _Inbox,
        pump: asyncio.Task[None],
    ) -> None:
        self._directory, self._process, self._limits = directory, process, limits
        self._stderr, self._inbox, self._pump = stderr, inbox, pump

    @classmethod
    async def start(
        cls, node: NodeCommand, runner: bytes, module: bytes, limits: Limits
    ) -> NodeProcess:
        """Write the files and start Node with an empty environment in that directory."""
        directory = None
        try:
            directory = await _make_directory(runner, module)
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
            if isinstance(error, OSError | ValueError):
                raise HookFailure("start_failed") from None
            raise
        assert process.stderr is not None and process.stdout is not None
        stderr = asyncio.ensure_future(_drain(process.stderr, limits.stderr_bytes))
        inbox = _Inbox(limits)
        pump = asyncio.ensure_future(inbox.pump(process.stdout))
        return cls(directory, process, limits, stderr, inbox, pump)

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
        return decode(await self._inbox.take())

    async def close(self) -> Ended:
        """Kill the process if it still runs, reap it, and always remove the directory."""
        if self._process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._process.kill()
        if self._process.stdin is not None:
            self._process.stdin.close()
        try:
            code = await self._process.wait()
            stderr, truncated = await self._stderr
            return Ended(self._process.pid, code, stderr, truncated)
        finally:
            for task in (self._stderr, self._pump):
                if not task.done():
                    task.cancel()
            removal = asyncio.ensure_future(
                asyncio.to_thread(shutil.rmtree, self._directory, True)
            )
            await asyncio.shield(removal)
