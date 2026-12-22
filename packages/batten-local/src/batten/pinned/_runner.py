"""The local runner: a fresh directory per run, pins checked, the program in its own
process group under the machine's network isolation, and the directory removed after."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import shutil
import signal
import stat
import tempfile
from asyncio.subprocess import PIPE
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from batten.executables import (
    Asset,
    ExecutableError,
    Finished,
    Job,
    Limits,
    asset_of,
)

from ._isolation import Isolation, probe

PREFIX = "batten-exec-"
EXIT_POLL = 0.02


def digest_of(path: str) -> str:
    """Streamed sha256 of the file as it is now; never cached."""
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            hasher.update(chunk)
    return hasher.hexdigest()


@dataclass(frozen=True)
class _Run:
    root: Path
    tool: Path
    work: Path
    home: Path
    tmp: Path

    @property
    def writable(self) -> tuple[Path, ...]:
        return (self.work, self.home, self.tmp)


def _write_new(path: Path, data: bytes, mode: int) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, mode)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)


def _materialize(job: Job) -> _Run:
    root = Path(os.path.realpath(tempfile.mkdtemp(prefix=PREFIX)))
    run = _Run(root, root / "tool", root / "work", root / "home", root / "tmp")
    try:
        for directory in (run.tool, run.work, run.home, run.tmp):
            directory.mkdir(mode=0o700)
        for name, asset in job.assets:
            _place_asset(run.tool / name, asset)
        run.tool.chmod(0o500)
        for path, data in job.files:
            target = run.work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_new(target, data, 0o600)
    except BaseException:
        _remove(root)
        raise
    return run


def _place_asset(target: Path, asset: Asset) -> None:
    """Read the asset once and write the bytes that matched the pin."""
    try:
        data = Path(asset.path).read_bytes()
    except OSError:
        raise ExecutableError("unavailable", "asset missing") from None
    if hashlib.sha256(data).hexdigest() != asset.sha256:
        raise ExecutableError("unavailable", "asset does not match its pin")
    _write_new(target, data, 0o500)


def _remove(root: Path) -> None:
    for directory in (
        root,
        *(p for p in root.rglob("*") if p.is_dir() and not p.is_symlink()),
    ):
        with contextlib.suppress(OSError):
            directory.chmod(0o700)
    shutil.rmtree(root, ignore_errors=True)


def _walk(work: Path) -> Iterator[tuple[str, Path, bool]]:
    """Every entry under `work` as (relative path, path, is a regular file); links and
    other non-regular entries are never followed."""
    for top, dirs, names in os.walk(work, followlinks=False):
        base = Path(top)
        for name in list(dirs):
            if (base / name).is_symlink():
                dirs.remove(name)
                yield (base / name).relative_to(work).as_posix(), base / name, False
        for name in names:
            path = base / name
            regular = stat.S_ISREG(os.lstat(path).st_mode)
            yield path.relative_to(work).as_posix(), path, regular


def _collect(
    run: _Run, job: Job
) -> tuple[tuple[tuple[str, bytes], ...], tuple[str, ...], tuple[str, ...]]:
    inputs = dict(job.files)
    limits: Limits = job.limits
    files: list[tuple[str, bytes]] = []
    skipped: list[str] = []
    present: set[str] = set()
    total = 0
    for relative, path, regular in _walk(run.work):
        if not regular:
            skipped.append(relative)
            continue
        present.add(relative)
        data = path.read_bytes()
        if inputs.get(relative) == data:
            continue
        total += len(data)
        files.append((relative, data))
        if len(files) > limits.output_files or total > limits.output_bytes:
            raise ExecutableError("run_limit", "output")
    removed = tuple(sorted(set(inputs) - present))
    return tuple(sorted(files)), removed, tuple(sorted(skipped))


async def _read_capped(
    stream: asyncio.StreamReader, limit: int, stop: Callable[[], None] | None = None
) -> tuple[bytes, bool]:
    """The first `limit` bytes, and whether more came; the rest is read and dropped so the
    pipe never fills. `stop` is called once, as soon as more came."""
    kept = bytearray()
    over = False
    while chunk := await stream.read(65536):
        room = limit - len(kept)
        if len(chunk) > room and not over and stop is not None:
            stop()
        over = over or len(chunk) > room
        kept += chunk[: max(room, 0)]
    return bytes(kept), over


async def _exited(process: asyncio.subprocess.Process) -> int:
    """The exit code as soon as the program exits. `Process.wait` also waits for every pipe
    to close, which a child the program left behind can hold open."""
    while process.returncode is None:
        await asyncio.sleep(EXIT_POLL)
    return process.returncode


def _kill_group(group: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal.SIGKILL)


class LocalRunner:
    """Runs pinned programs on this machine. `isolation` defaults to the strongest the
    machine allows (see `probe`)."""

    def __init__(self, isolation: Isolation | None = None) -> None:
        self.isolation = isolation or probe()
        self._groups: dict[str, int] = {}

    @property
    def network_denied(self) -> bool:
        return self.isolation.network_denied

    async def kill(self, job_id: str) -> None:
        group = self._groups.get(job_id)
        if group is not None:
            _kill_group(group)

    async def run(self, job: Job) -> Finished:
        if job.network:
            raise ExecutableError("unavailable", "network is not granted in version 1")
        run = await asyncio.to_thread(_materialize, job)
        try:
            return await self._start(job, run)
        finally:
            await asyncio.shield(asyncio.to_thread(_remove, run.root))

    def _argv(self, job: Job, run: _Run) -> list[str]:
        named = dict(job.assets)
        argv = [job.executable]
        for arg in job.argv:
            name = asset_of(arg)
            if name is not None and name not in named:
                raise ExecutableError("unknown_tool", "asset not bound")
            argv.append(str(run.tool / name) if name is not None else arg)
        return self.isolation.wrap(argv, run.writable)

    async def _start(self, job: Job, run: _Run) -> Finished:
        argv = self._argv(job, run)
        try:
            found = await asyncio.to_thread(digest_of, job.executable)
        except OSError:
            raise ExecutableError("unavailable", "executable missing") from None
        if found != job.sha256:
            raise ExecutableError("unavailable", "executable does not match its pin")
        environment = {
            "HOME": str(run.home),
            "TMPDIR": str(run.tmp),
            "PATH": str(run.tool),
            "LANG": "C.UTF-8",
        }
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=PIPE,
                stdout=PIPE,
                stderr=PIPE,
                env=environment,
                cwd=run.work,
                start_new_session=True,
            )
        except OSError:
            raise ExecutableError("unavailable", "start failed") from None
        self._groups[job.id] = process.pid
        try:
            return await self._finish(job, run, process)
        finally:
            _kill_group(process.pid)
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await asyncio.shield(_exited(process))
            _kill_group(process.pid)
            self._groups.pop(job.id, None)

    async def _finish(
        self, job: Job, run: _Run, process: asyncio.subprocess.Process
    ) -> Finished:
        assert process.stdin and process.stdout and process.stderr
        limits = job.limits
        out = asyncio.ensure_future(
            _read_capped(
                process.stdout, limits.stdout_bytes, lambda: _kill_group(process.pid)
            )
        )
        err = asyncio.ensure_future(_read_capped(process.stderr, limits.stderr_bytes))
        try:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                process.stdin.write(job.stdin)
                await process.stdin.drain()
            process.stdin.close()
            code = await _exited(process)
            _kill_group(process.pid)
            (stdout, over), (stderr, truncated) = await asyncio.gather(out, err)
        finally:
            for task in (out, err):
                task.cancel()
        if over:
            raise ExecutableError("run_limit", "stdout")
        files, removed, skipped = await asyncio.to_thread(_collect, run, job)
        return Finished(code, stdout, stderr, truncated, files, removed, skipped)
