"""Declared tools, the operator's ceilings and the run value types (CONTRACT-040)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
DIGEST = re.compile(r"[0-9a-f]{64}")
PERSON = re.compile(r"[A-Za-z0-9_.@-]{1,128}")
TOOL_PREFIX = "{tool}/"
WORK = "{work}"
MAX_ARGS = 256
MAX_ARG = 4096
MAX_PATH = 1024


class ExecutableError(Exception):
    """A refusal with a stable code: `unknown_tool`, `invalid_request`, `run_limit`,
    `unavailable`, `backpressure`, `capability_unavailable` or `permission_denied`."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class ToolSpec:
    """A declared tool. It names no path, digest or backend."""

    id: str
    args: tuple[str, ...] = ()
    timeout_ms: int | None = None


@dataclass(frozen=True)
class Declaration:
    tools: tuple[ToolSpec, ...] = ()


@dataclass(frozen=True)
class Limits:
    """Ceilings. The operator sets them; a declaration may only lower the wall clock."""

    wall_clock_ms: int = 60_000
    stdout_bytes: int = 4 << 20
    stderr_bytes: int = 64 << 10
    input_files: int = 10_000
    input_bytes: int = 64 << 20
    output_files: int = 10_000
    output_bytes: int = 64 << 20
    concurrency: int = 2


@dataclass(frozen=True)
class Asset:
    """A support file the operator pins: where it is and the sha256 it must have."""

    path: str
    sha256: str


@dataclass(frozen=True)
class Job:
    """What a runner is asked to do. `prefix` is the operator's approved prefix, where
    `{tool}/<name>` names an asset; `args` are the caller's. In both, `{work}` alone or
    followed by `/` names the directory that holds the caller's files."""

    id: str
    executable: str
    sha256: str
    assets: tuple[tuple[str, Asset], ...]
    prefix: tuple[str, ...]
    args: tuple[str, ...]
    files: tuple[tuple[str, bytes], ...]
    stdin: bytes
    limits: Limits
    wall_clock_ms: int
    network: bool = False


@dataclass(frozen=True)
class Finished:
    """What a runner reports. The client checks the ceilings again."""

    exit_code: int
    stdout: bytes
    stderr: bytes
    stderr_truncated: bool
    files: tuple[tuple[str, bytes], ...] = ()
    removed: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()


@dataclass(frozen=True)
class Ran:
    exit_code: int
    stdout: bytes
    stderr: bytes
    stderr_truncated: bool
    files: Mapping[str, bytes]
    removed: tuple[str, ...]
    skipped: tuple[str, ...]
    duration_ms: int


def path_ok(path: object) -> bool:
    """A relative POSIX path that stays inside the run's directory."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH:
        return False
    if path.startswith("/") or "\\" in path or "\x00" in path:
        return False
    return all(part not in {"", ".", ".."} for part in path.split("/"))


def check_files(files: Mapping[str, bytes], limits: Limits) -> None:
    """Refuse a bad path, a file that is also a directory, or too many files or bytes."""
    if len(files) > limits.input_files:
        raise ExecutableError("invalid_request", "files")
    total = 0
    for path, data in files.items():
        if not path_ok(path) or not isinstance(data, bytes):
            raise ExecutableError("invalid_request", "files")
        total += len(data)
    if total > limits.input_bytes:
        raise ExecutableError("invalid_request", "files")
    parents = {
        "/".join(path.split("/")[:end])
        for path in files
        for end in range(1, path.count("/") + 1)
    }
    if parents & set(files):
        raise ExecutableError("invalid_request", "files")


def check_args(args: Sequence[str]) -> tuple[str, ...]:
    if isinstance(args, (str, bytes)) or len(args) > MAX_ARGS:
        raise ExecutableError("invalid_request", "args")
    for arg in args:
        if not isinstance(arg, str) or len(arg) > MAX_ARG or "\x00" in arg:
            raise ExecutableError("invalid_request", "args")
    return tuple(args)


def asset_of(arg: str) -> str | None:
    """The asset an argument names, or None when it names none."""
    return arg.removeprefix(TOOL_PREFIX) if arg.startswith(TOOL_PREFIX) else None


def resolve(arg: str, tool: str, work: str) -> str:
    """An argument with its placeholders replaced by the run's directories."""
    name = asset_of(arg)
    if name is not None:
        return f"{tool}/{name}"
    if arg == WORK or arg.startswith(WORK + "/"):
        return work + arg.removeprefix(WORK)
    return arg


def check_caller_args(args: Sequence[str]) -> tuple[str, ...]:
    """The caller's arguments: bounded, and never naming an asset."""
    found = check_args(args)
    if any(arg.startswith("{tool}") for arg in found):
        raise ExecutableError("invalid_request", "args")
    return found


def _tool(item: object) -> ToolSpec:
    if not isinstance(item, Mapping) or "id" not in item:
        raise ExecutableError("invalid_request", "tool")
    if not set(item) <= {"id", "args", "timeout_ms"}:
        raise ExecutableError("invalid_request", "tool")
    ident, args, timeout = item["id"], item.get("args", ()), item.get("timeout_ms")
    if not isinstance(ident, str) or not NAME.fullmatch(ident):
        raise ExecutableError("invalid_request", "tool")
    if not isinstance(args, Sequence):
        raise ExecutableError("invalid_request", "args")
    found = check_args(args)
    for arg in found:
        name = asset_of(arg)
        if name is not None and not ASSET.fullmatch(name):
            raise ExecutableError("invalid_request", "args")
    if timeout is not None and (type(timeout) is not int or timeout < 1):
        raise ExecutableError("invalid_request", "timeout_ms")
    return ToolSpec(ident, found, timeout)


def parse_declaration(settings: object) -> Declaration:
    """Validate `{tools: [{id, args?, timeout_ms?}, ...]}`."""
    if not isinstance(settings, Mapping) or set(settings) != {"tools"}:
        raise ExecutableError("invalid_request", "settings")
    items = settings["tools"]
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)) or not items:
        raise ExecutableError("invalid_request", "tools")
    found = tuple(_tool(item) for item in items)
    if len({t.id for t in found}) != len(found):
        raise ExecutableError("invalid_request", "tools")
    return Declaration(found)
