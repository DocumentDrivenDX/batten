"""Client for `batten.browser/1` (CONTRACT-025): render an approved page to PNG or PDF.

The library enforces the contract and refuses to run without a sandbox and proxy the
operator declared. The isolation boundary itself is the operator's sandbox and proxy."""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

from ._throttle import Throttle
from ._values import (
    FORMATS,
    MAGIC,
    MAX_PATH,
    PERSON,
    TYPES,
    BrowserError,
    Declaration,
    Job,
    Limits,
    Refused,
    Rendered,
    SourceSpec,
    host_ok,
    split_entry,
)

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class Sandbox(Protocol):
    """An operator-declared isolation provider: a fresh disposable sandbox per render, a
    new browser profile, no route out except the operator's proxy."""

    async def render(self, job: Job) -> bytes:
        """Return the output bytes; raise `Refused` when any request was blocked."""
        ...

    async def kill(self, job_id: str) -> None:
        """Destroy the sandbox. The host calls this on timeout; it never asks to stop."""
        ...


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


@dataclass(frozen=True)
class SourceBinding:
    """The operator's approval of one source: provider, profile pin, proxy, hosts, formats
    and ceilings, and who approved it."""

    backend: Sandbox
    sandbox: str
    profile: str
    proxy: str
    hosts: tuple[str, ...]
    approved_by: str
    formats: frozenset[str] = FORMATS
    limits: Limits = Limits()
    approved_at: str = ""


@dataclass(frozen=True)
class Link:
    """What the host knows of a declared egress connection: its host and whether it names
    a secret (a browser source may not)."""

    host: str
    secret: bool = False


def _approved(binding: SourceBinding) -> bool:
    entries = [split_entry(h) for h in binding.hosts]
    return bool(
        binding.sandbox
        and binding.profile
        and binding.proxy
        and PERSON.fullmatch(binding.approved_by)
        and entries
        and all(host_ok(host) for host, _ in entries)
        and all("//" not in prefix for _, prefix in entries)
    )


def admit(
    declaration: Declaration,
    bindings: Mapping[str, SourceBinding],
    connections: Mapping[str, Link],
) -> None:
    """Refuse with `unknown_source` unless every declared source is bound with a declared
    sandbox and proxy, names only approved hosts, and carries no secret."""
    for spec in declaration.sources:
        binding = bindings.get(spec.id)
        if binding is None or not _approved(binding):
            raise BrowserError("unknown_source", spec.id)
        if spec.connection is None:
            continue
        link = connections.get(spec.connection)
        approved = {split_entry(h)[0] for h in binding.hosts}
        if link is None or link.secret or link.host not in approved:
            raise BrowserError("unknown_source", spec.id)


def _host_and_prefix(
    spec: SourceSpec, binding: SourceBinding, links: Mapping[str, Link]
) -> tuple[str, str]:
    wanted = (
        links[spec.connection].host
        if spec.connection is not None
        else split_entry(binding.hosts[0])[0]
    )
    for entry in binding.hosts:
        host, prefix = split_entry(entry)
        if host == wanted:
            return host, prefix
    raise BrowserError("unknown_source", spec.id)


def _path(path: str | None, prefix: str) -> str:
    value = path or prefix or "/"
    lowered = value.lower()
    clean = (
        value.startswith("/")
        and not value.startswith("//")
        and len(value) <= MAX_PATH
        and all(32 < ord(c) < 127 for c in value)
        and not set(value) & set("\\#?")
        and ".." not in value.split("/")
        and not any(bad in lowered for bad in ("%2e", "%2f", "%5c", "%00"))
    )
    if not clean or (prefix and value != prefix and not value.startswith(prefix + "/")):
        raise BrowserError("invalid_request", "path")
    return value


def _viewport(value: object, ceiling: tuple[int, int]) -> tuple[int, int]:
    if value is None:
        return min(1280, ceiling[0]), min(800, ceiling[1])
    if not isinstance(value, tuple) or len(value) != 2:
        raise BrowserError("invalid_request", "viewport")
    width, height = value
    if type(width) is not int or type(height) is not int:
        raise BrowserError("invalid_request", "viewport")
    if not (1 <= width <= ceiling[0] and 1 <= height <= ceiling[1]):
        raise BrowserError("invalid_request", "viewport")
    return width, height


def _query(query: Mapping[str, str] | None) -> str:
    if not query:
        return ""
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in query.items()):
        raise BrowserError("invalid_request", "query")
    text = urlencode(query)
    if len(text) > MAX_PATH:
        raise BrowserError("invalid_request", "query")
    return "?" + text


class Source:
    def __init__(self, owner: Browser, spec: SourceSpec) -> None:
        self._owner, self.spec = owner, spec

    async def render(
        self,
        *,
        format: str,
        path: str | None = None,
        query: Mapping[str, str] | None = None,
        viewport: tuple[int, int] | None = None,
    ) -> Rendered:
        """Render the source's approved page. `path` and `query` must stay inside the
        approved pattern; a caller never supplies a scheme or a host."""
        return await self._owner.render(self.spec, format, path, query, viewport)


class Browser:
    def __init__(
        self,
        declaration: Declaration,
        bindings: Mapping[str, SourceBinding],
        connections: Mapping[str, Link],
        throttle: Throttle,
        authority: Authority | None = None,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._declaration = declaration
        self._specs = {s.id: s for s in declaration.sources}
        self._bindings, self._links = bindings, connections
        self._throttle, self._authority = throttle, authority
        self._clock, self._sleep = clock, sleep

    def source(self, id: str) -> Source:
        spec = self._specs.get(id)
        if spec is None or id not in self._bindings:
            raise BrowserError("unknown_source", id)
        return Source(self, spec)

    async def render(
        self,
        spec: SourceSpec,
        format: str,
        path: str | None,
        query: Mapping[str, str] | None,
        viewport: tuple[int, int] | None,
    ) -> Rendered:
        binding = self._bindings[spec.id]
        if format not in self._declaration.formats & binding.formats:
            raise BrowserError("unknown_source", spec.id)
        host, prefix = _host_and_prefix(spec, binding, self._links)
        limits = binding.limits
        url = f"https://{host}{_path(path, prefix)}{_query(query)}"
        size = _viewport(viewport, limits.viewport)
        name = f"browser:render:{spec.id}"
        started, outcome = self._clock(), "ok"
        output = 0
        try:
            if self._authority is not None:
                await self._authority.check(name)
            data = await self._run(spec, binding, format, url, size)
            output = len(data)
            return Rendered(data, format, TYPES[format], self._ms(started))
        except BrowserError as error:
            outcome = error.code
            raise
        finally:
            if self._authority is not None:
                # Application, source, format, outcome, bytes, duration and approver;
                # never the path, query, page content, a header or the output.
                note = f"{outcome} {format} bytes={output} ms={self._ms(started)}"
                await self._authority.observe(
                    name, f"{note} by={binding.approved_by}", False
                )

    def _ms(self, started: float) -> int:
        return int((self._clock() - started) * 1000)

    async def _run(
        self,
        spec: SourceSpec,
        binding: SourceBinding,
        format: str,
        url: str,
        size: tuple[int, int],
    ) -> bytes:
        limits = binding.limits
        pages = min(limits.pages, self._declaration.max_pages or limits.pages)
        job = Job(
            uuid.uuid4().hex,
            url,
            format,
            size,
            limits.wall_clock_ms,
            limits.memory_bytes,
            limits.output_bytes,
            limits.requests,
            pages,
            binding.proxy,
            binding.sandbox,
            binding.profile,
            binding.hosts,
        )
        self._throttle.acquire(spec.id, limits)
        started = self._clock()
        try:
            data = await asyncio.wait_for(
                binding.backend.render(job), limits.wall_clock_ms / 1000
            )
        except TimeoutError:
            with contextlib.suppress(Exception):
                await binding.backend.kill(job.id)
            raise BrowserError("render_limit", spec.id) from None
        except Refused:
            self._throttle.refused(spec.id)
            floor = limits.refusal_floor_ms / 1000 - (self._clock() - started)
            if floor > 0:
                await self._sleep(floor)
            raise BrowserError("egress_refused", spec.id) from None
        except BrowserError:
            raise
        except Exception:
            raise BrowserError("unavailable", spec.id) from None
        finally:
            self._throttle.release(spec.id)
        if len(data) > limits.output_bytes:
            raise BrowserError("render_limit", spec.id)
        if not data.startswith(MAGIC[format]):
            raise BrowserError("unavailable", spec.id)
        return data


class BrowserContext(Protocol):
    def browser(self) -> Browser: ...


def source(context: BrowserContext, id: str) -> Source:
    return context.browser().source(id)


def create_browser(
    declaration: Declaration,
    bindings: Mapping[str, SourceBinding],
    connections: Mapping[str, Link],
    throttle: Throttle,
    authority: Authority | None = None,
) -> Browser:
    admit(declaration, bindings, connections)
    return Browser(declaration, bindings, connections, throttle, authority)
