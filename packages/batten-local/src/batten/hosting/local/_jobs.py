"""Local execution of runs and schedules: operations invoked as the application itself."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping

from batten.contracts import OperationCall
from batten.jobs import JobSpec, RunRecord, ScheduleSpec, StoreBackend, Supervisor
from batten.jobs.sqlite import SqliteStore
from batten.runtime import Host

from ._identity import LocalIdentities


class HostExecutor:
    """Runs a job's function as one admitted operation under a batch service identity.

    The operation goes through the same admission, identity check, audit and timeout as a
    request, so a run is bounded by the host's per-call timeout. The run id is the
    operation's idempotency key.
    """

    def __init__(self, host: Host, identities: LocalIdentities, subject: str) -> None:
        self._host, self._identities, self._subject = host, identities, subject

    async def run(
        self, spec: JobSpec, inputs: Mapping[str, object], record: RunRecord
    ) -> str | None:
        actor = self._identities.service(self._subject)
        if actor is None:
            return "service_identity_unavailable"
        try:
            scope = await self._host.open_scope(actor, record.run_id)
            try:
                outcome = await self._host.invoke(
                    OperationCall(
                        spec.function, inputs, actor, key=record.run_id, scope=scope
                    )
                )
            finally:
                await self._host.close_scope(scope)
        finally:
            self._identities.release(actor)
        return None if outcome.status == "succeeded" else outcome.code or outcome.status


class LocalJobs:
    """A SQLite store, a supervisor and its loop for one local host."""

    def __init__(
        self,
        store: SqliteStore,
        host: Host,
        identities: LocalIdentities,
        subject: str,
        jobs: tuple[JobSpec, ...],
        schedules: tuple[ScheduleSpec, ...],
        interval: float,
    ) -> None:
        self.store = store
        self.backend = StoreBackend(self.store)
        self._interval = interval
        self.supervisor = Supervisor(
            self.store,
            HostExecutor(host, identities, subject),
            jobs,
            schedules,
            access=lambda schedule: _allowed(identities, subject, schedule),
        )
        self._loop: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Fail runs a dead process left running, then begin ticking."""
        await self.supervisor.recover()
        self._loop = asyncio.create_task(self.supervisor.run_forever(self._interval))

    async def tick(self) -> None:
        """One pass; safe to call from cron or a script alongside a running host."""
        await self.supervisor.tick()

    async def aclose(self) -> None:
        if self._loop is not None:
            self._loop.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop
            self._loop = None
        await self.supervisor.drain()


async def _allowed(
    identities: LocalIdentities, subject: str, schedule: ScheduleSpec
) -> bool:
    return identities.can(subject, schedule.function)
