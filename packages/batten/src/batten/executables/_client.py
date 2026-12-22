"""Client for `batten.executables/1` (CONTRACT-040): run an operator-pinned program on a
directory of the caller's files.

The library enforces the contract and refuses to run without a runner the operator declared.
The isolation boundary itself is the runner's operating-system sandbox."""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol

from batten.contracts import outcome_of, recorded

from ._values import (
    ASSET,
    DIGEST,
    PERSON,
    Asset,
    Declaration,
    ExecutableError,
    Finished,
    Job,
    Limits,
    Ran,
    ToolSpec,
    asset_of,
    check_args,
    check_caller_args,
    check_files,
    path_ok,
)

Clock = Callable[[], float]


class Runner(Protocol):
    """An operator-declared provider: a fresh directory per run, the pin checked just
    before the program starts, and no network unless it says it cannot deny it."""

    @property
    def network_denied(self) -> bool:
        """True when this runner denies every socket to the programs it starts."""
        ...

    async def run(self, job: Job) -> Finished:
        """Run the job to its end. Raise `ExecutableError` for a pin mismatch
        (`unavailable`) or a passed output ceiling (`run_limit`)."""
        ...

    async def kill(self, job_id: str) -> None:
        """Kill the job's whole process group. The client calls this on timeout."""
        ...


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


@dataclass(frozen=True)
class ToolBinding:
    """The operator's approval of one tool: the runner, the pinned executable and assets,
    the exact argument prefix, the ceilings, and who approved it. The prefix decides what
    program runs under an interpreter; a declaration with any other prefix is refused."""

    runner: Runner
    executable: str
    sha256: str
    approved_by: str
    args: tuple[str, ...] = ()
    assets: Mapping[str, Asset] = field(default_factory=dict)
    limits: Limits = Limits()
    unisolated: bool = False
    approved_at: str = ""


class Concurrency:
    """Runs in flight per tool, shared by every scope the host serves."""

    def __init__(self) -> None:
        self._running: dict[str, int] = {}

    def acquire(self, tool: str, ceiling: int) -> None:
        if self._running.get(tool, 0) >= ceiling:
            raise ExecutableError("backpressure", tool)
        self._running[tool] = self._running.get(tool, 0) + 1

    def release(self, tool: str) -> None:
        self._running[tool] = max(self._running.get(tool, 0) - 1, 0)


def _approved(spec: ToolSpec, binding: ToolBinding) -> bool:
    named = {asset_of(arg) for arg in spec.args} - {None}
    return bool(
        binding.executable.startswith("/")
        and path_ok(binding.executable[1:])
        and DIGEST.fullmatch(binding.sha256)
        and PERSON.fullmatch(binding.approved_by)
        and all(
            ASSET.fullmatch(name)
            and asset.path.startswith("/")
            and DIGEST.fullmatch(asset.sha256)
            for name, asset in binding.assets.items()
        )
        and named <= set(binding.assets)
        and tuple(spec.args) == tuple(binding.args)
        and (binding.runner.network_denied or binding.unisolated)
    )


def admit(declaration: Declaration, bindings: Mapping[str, ToolBinding]) -> None:
    """Refuse with `unknown_tool` unless every declared tool is bound with a declared runner
    that denies the network (or an explicit `unisolated`), a pinned executable, the very
    argument prefix the operator approved, and every asset that prefix names."""
    for spec in declaration.tools:
        binding = bindings.get(spec.id)
        if binding is None or not _approved(spec, binding):
            raise ExecutableError("unknown_tool", spec.id)


class Tool:
    def __init__(self, owner: Executables, spec: ToolSpec) -> None:
        self._owner, self.spec = owner, spec

    async def run(
        self,
        args: Sequence[str] = (),
        *,
        files: Mapping[str, bytes] | None = None,
        stdin: bytes = b"",
    ) -> Ran:
        """Run the tool once on `files`, with the declared prefix and then `args`."""
        return await self._owner.run(self.spec, args, files or {}, stdin)


class Executables:
    def __init__(
        self,
        declaration: Declaration,
        bindings: Mapping[str, ToolBinding],
        concurrency: Concurrency,
        authority: Authority | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self._specs = {t.id: t for t in declaration.tools}
        self._bindings, self._concurrency = bindings, concurrency
        self._authority, self._clock = authority, clock

    def tool(self, id: str) -> Tool:
        spec = self._specs.get(id)
        if spec is None or id not in self._bindings:
            raise ExecutableError("unknown_tool", id)
        return Tool(self, spec)

    async def run(
        self,
        spec: ToolSpec,
        args: Sequence[str],
        files: Mapping[str, bytes],
        stdin: bytes,
    ) -> Ran:
        binding = self._bindings[spec.id]
        limits = binding.limits
        caller = check_caller_args(args)
        check_args([*spec.args, *caller])
        check_files(files, limits)
        if not isinstance(stdin, bytes) or len(stdin) > limits.input_bytes:
            raise ExecutableError("invalid_request", "stdin")
        name = f"executables:run:{spec.id}"
        started = self._clock()
        seen: dict[str, int] = {"exit": -1, "out_files": 0, "out_bytes": 0}
        inward = (len(files), sum(len(d) for d in files.values()) + len(stdin))

        async def run() -> Ran:
            ran = await self._run(spec, binding, caller, files, stdin)
            seen["exit"] = ran.exit_code
            seen["out_files"] = len(ran.files)
            seen["out_bytes"] = sum(len(d) for d in ran.files.values())
            return ran

        def outcome(error: BaseException | None) -> str:
            # CONTRACT-040
            return (
                f"{outcome_of(error)} exit={seen['exit']} sha256={binding.sha256}"
                f" in={inward[0]}/{inward[1]}"
                f" out={seen['out_files']}/{seen['out_bytes']}"
                f" ms={self._ms(started)} by={binding.approved_by}"
            )

        return await recorded(
            self._authority, name, False, run, ExecutableError, outcome
        )

    def _ms(self, started: float) -> int:
        return int((self._clock() - started) * 1000)

    async def _run(
        self,
        spec: ToolSpec,
        binding: ToolBinding,
        caller: tuple[str, ...],
        files: Mapping[str, bytes],
        stdin: bytes,
    ) -> Ran:
        limits = binding.limits
        wall = min(limits.wall_clock_ms, spec.timeout_ms or limits.wall_clock_ms)
        job = Job(
            uuid.uuid4().hex,
            binding.executable,
            binding.sha256,
            tuple(sorted(binding.assets.items())),
            tuple(binding.args),
            caller,
            tuple(sorted(files.items())),
            stdin,
            limits,
            wall,
        )
        self._concurrency.acquire(spec.id, limits.concurrency)
        started = self._clock()
        try:
            done = await asyncio.wait_for(binding.runner.run(job), wall / 1000)
        except TimeoutError:
            with contextlib.suppress(Exception):
                await binding.runner.kill(job.id)
            raise ExecutableError("run_limit", spec.id) from None
        except ExecutableError:
            raise
        except Exception:
            raise ExecutableError("unavailable", spec.id) from None
        finally:
            self._concurrency.release(spec.id)
        return _checked(spec.id, done, limits, self._ms(started))


def _checked(tool: str, done: Finished, limits: Limits, ms: int) -> Ran:
    """Hold the runner's report to the ceilings and the path rule again."""
    total = sum(len(data) for _, data in done.files)
    if (
        len(done.stdout) > limits.stdout_bytes
        or len(done.files) > limits.output_files
        or total > limits.output_bytes
    ):
        raise ExecutableError("run_limit", tool)
    paths = [p for p, _ in done.files] + list(done.removed) + list(done.skipped)
    if not all(path_ok(p) for p in paths):
        raise ExecutableError("unavailable", tool)
    return Ran(
        done.exit_code,
        done.stdout,
        done.stderr[: limits.stderr_bytes],
        done.stderr_truncated or len(done.stderr) > limits.stderr_bytes,
        MappingProxyType(dict(done.files)),
        tuple(done.removed),
        tuple(done.skipped),
        ms,
    )


class ExecutablesContext(Protocol):
    def executables(self) -> Executables: ...


def tool(context: ExecutablesContext, id: str) -> Tool:
    return context.executables().tool(id)


def create_executables(
    declaration: Declaration,
    bindings: Mapping[str, ToolBinding],
    concurrency: Concurrency,
    authority: Authority | None = None,
) -> Executables:
    admit(declaration, bindings)
    return Executables(declaration, bindings, concurrency, authority)
