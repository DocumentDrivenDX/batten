"""`ChromiumSandbox`: one `chrome-headless-shell` per render, on a pipe, behind a job proxy."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from batten.browser import BrowserError, Job, Refused

from . import _flags
from ._cdp import CdpError, CdpPipe, Message
from ._pin import BinaryPin
from ._policy import AddressPolicy, RequestPolicy, Resolver, SystemResolver
from ._proxy import Dialer, JobProxy, _open
from ._reap import write_lock
from ._session import Session
from ._watch import Watchdog, kill_group

LAUNCHER = Path(__file__).with_name("_launch.py")
SLACK_MS = 250
PIPE_OVERHEAD = 64 << 10


@dataclass(frozen=True)
class Attested:
    """What a binding may claim: the sandbox identity strings this provider computed, the
    flag profile and the proxy kind."""

    sandboxes: frozenset[str]
    profile: str = _flags.PROFILE
    proxy: str = _flags.PROXY_KIND


@dataclass
class _Flags:
    refused: bool = False


@dataclass
class _Running:
    group: int
    killed: bool = False


@dataclass
class Resources:
    """Process-count and disk ceilings the job's watchdog enforces beside the job's memory."""

    processes: int = 64
    disk_bytes: int = 256 << 20
    cpu_seconds: int = 120


@dataclass
class ChromiumSandbox:
    """Implements `batten.browser.Sandbox`. Nothing here keeps state between renders except
    the registry of running groups, which `kill` and `close` use."""

    pin: BinaryPin
    attested: Attested
    resolver: Resolver = field(default_factory=SystemResolver)
    policy: AddressPolicy = field(default_factory=AddressPolicy)
    dialer: Dialer | None = None
    nosandbox: bool = False
    libraries: str | None = None
    spki: str | None = None
    root: Path | None = None
    resources: Resources = field(default_factory=Resources)
    navigate_to: str | None = None  # qualification only; configuration never sets it
    command: Callable[[str, str, int, bool, str | None], list[str]] = _flags.command

    def __post_init__(self) -> None:
        self._running: dict[str, _Running] = {}
        # For the qualification runner: the last job's group and directory, to prove both gone.
        self.last_group: int | None = None
        self.last_directory: Path | None = None

    async def kill(self, job_id: str) -> None:
        """Destroy the job's process group. Idempotent, and safe after completion."""
        running = self._running.get(job_id)
        if running is not None:
            running.killed = True
            kill_group(running.group)

    def _check(self, job: Job) -> None:
        a = self.attested
        if (
            job.sandbox not in a.sandboxes
            or job.profile != a.profile
            or job.proxy != a.proxy
            or sys.platform == "win32"
        ):
            raise BrowserError("unavailable", "binding does not match provider")

    async def render(self, job: Job) -> bytes:
        self._check(job)
        deadline = max(0.5, job.wall_clock_ms / 1000 - SLACK_MS / 1000)
        directory = Path(tempfile.mkdtemp(prefix="batten-browser-", dir=self.root))
        directory.chmod(0o700)
        self.last_directory = directory
        try:
            async with asyncio.timeout(deadline):
                return await self._render(job, directory)
        except TimeoutError:
            raise BrowserError("render_limit", "deadline") from None
        finally:
            await self._cleanup(job, directory)

    async def _cleanup(self, job: Job, directory: Path) -> None:
        await self.kill(job.id)
        self._running.pop(job.id, None)
        for _ in range(40):
            # A killed browser can still be closing files for a moment.
            shutil.rmtree(directory, ignore_errors=True)
            if not directory.exists():
                break
            await asyncio.sleep(0.05)

    def _spawn(
        self, job: Job, directory: Path, port: int
    ) -> tuple[subprocess.Popen[bytes], int, int]:
        self.pin.verify()
        profile = directory / "profile"
        profile.mkdir(mode=0o700)
        to_child, from_parent = os.pipe()
        from_child, to_parent = os.pipe()
        argv = self.command(
            str(self.pin.path), str(profile), port, self.nosandbox, self.spki
        )
        env = {"HOME": str(profile), "TMPDIR": str(directory), "LANG": "C"}
        if self.libraries:
            env["LD_LIBRARY_PATH"] = self.libraries
        launch = [
            sys.executable,
            "-I",
            str(LAUNCHER),
            str(to_child),
            str(to_parent),
            str(self.resources.cpu_seconds),
            str(self.resources.disk_bytes),
            json.dumps(env),
            "--",
            *argv,
        ]
        try:
            process = subprocess.Popen(
                launch,
                env={"LANG": "C"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                pass_fds=(to_child, to_parent),
                start_new_session=True,
                cwd=directory,
            )
        finally:
            os.close(to_child)
            os.close(to_parent)
        return process, from_child, from_parent

    async def _render(self, job: Job, directory: Path) -> bytes:
        loop = asyncio.get_running_loop()
        flags = _Flags()

        def refuse() -> None:
            flags.refused = True
            self._kill_now(job.id)

        proxy = JobProxy(
            job.hosts, self.resolver, self.policy, job.requests, self._dialer(), refuse
        )
        port = await proxy.start()
        try:
            process, read_fd, write_fd = self._spawn(job, directory, port)
        except BaseException:
            await proxy.stop()
            raise
        group = self.last_group = process.pid
        write_lock(directory, group)
        self._running[job.id] = _Running(group)
        limit = job.output_bytes * 4 // 3 + PIPE_OVERHEAD
        dog = Watchdog(
            group,
            directory / "profile",
            job.memory_bytes,
            self.resources.processes,
            self.resources.disk_bytes,
        )
        session = Session(
            job,
            RequestPolicy(job.hosts, job.requests),
            proxy.credential,
            refuse,
            lambda handler: CdpPipe(read_fd, write_fd, limit, handler),
        )
        session.url = self.navigate_to
        watching = loop.create_task(dog.run())
        try:
            return await self._drive(job, session, flags, dog)
        finally:
            watching.cancel()
            kill_group(group)
            await session.close()
            await proxy.stop()
            for fd in (read_fd, write_fd):
                with contextlib.suppress(OSError):
                    os.close(fd)
            await asyncio.to_thread(self._reap, process)

    def _dialer(self) -> Dialer:
        return self.dialer if self.dialer is not None else _open

    @staticmethod
    def _reap(process: subprocess.Popen[bytes]) -> None:
        with contextlib.suppress(Exception):
            process.wait(timeout=5)

    def _kill_now(self, job_id: str) -> None:
        running = self._running.get(job_id)
        if running is not None:
            kill_group(running.group)

    async def _drive(
        self, job: Job, session: Session, flags: _Flags, dog: Watchdog
    ) -> bytes:
        session.pipe.start()
        try:
            data = await self._steps(job, session, flags)
        except (CdpError, KeyError, IndexError):
            raise self._explain(session, flags, dog) from None
        if flags.refused:
            raise Refused
        return data

    @staticmethod
    async def _steps(job: Job, session: Session, flags: _Flags) -> bytes:
        await session.open()
        await session.navigate(job.wall_clock_ms / 1000 * 0.8)
        if flags.refused:
            raise Refused
        if session.main_failed:
            raise BrowserError("unavailable", "main frame")
        return await session.capture()

    @staticmethod
    def _explain(session: Session, flags: _Flags, dog: Watchdog) -> Exception:
        if flags.refused:
            return Refused()
        if dog.tripped is not None or session.pipe.overflowed:
            return BrowserError("render_limit", "limit")
        return BrowserError("unavailable", "browser")


__all__ = ["Attested", "ChromiumSandbox", "Message", "Resources"]
