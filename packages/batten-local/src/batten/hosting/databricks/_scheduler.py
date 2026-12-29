from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace

from batten.capabilities import HostCapabilities
from batten.contracts import Actor, Execution, Observations
from batten.hosting.local import HostExecutor
from batten.jobs import Clock, RunRecord, ScheduleSpec, Store, Supervisor
from batten.notify import parse_channels
from batten.postgres import StoreFamily
from batten.runtime import Host

from ._capabilities import DatabricksBindings
from ._deployment import Deployment
from ._job import job_host
from ._jobs_plan import NOTICE_TEMPLATE, JobsPlan, run_store
from .identity import DatabricksIdentities

NOTICE_STATES = frozenset({"failed", "timed_out", "interrupted"})
INTERVAL_SECONDS = 15.0
DRAIN_SECONDS = 5.0
NOTICE_SECONDS = 30.0

log = logging.getLogger(__name__)


class BatchActors:
    def __init__(self, identities: DatabricksIdentities) -> None:
        self._identities = identities

    def service(self, subject: str) -> Actor | None:
        actor = self._identities.batch_actor()
        return actor if actor.subject == subject else None

    def release(self, actor: Actor) -> None:
        return None


class Scheduler:
    def __init__(
        self,
        deployment: Deployment,
        plan: JobsPlan,
        host: Host,
        identities: DatabricksIdentities,
        capabilities: HostCapabilities | None,
        store: Store,
        clock: Clock | None = None,
    ) -> None:
        self._deployment, self._plan, self._host = deployment, plan, host
        self._identities, self._capabilities, self._store = (
            identities,
            capabilities,
            store,
        )
        self.supervisor = Supervisor(
            store,
            HostExecutor(host, BatchActors(identities), plan.run_as),
            plan.jobs,
            plan.schedules,
            access=self._allowed,
            capacity=plan.concurrency,
            ended=self._ended,
            **({} if clock is None else {"clock": clock}),
        )

    async def _allowed(self, schedule: ScheduleSpec) -> bool:
        actor = self._identities.batch_actor()
        return await self._identities.check(actor, schedule.function)

    async def _ended(self, record: RunRecord, state: str, code: str | None) -> None:
        if state in NOTICE_STATES:
            await self._notify(record, state, code)

    async def recover(self) -> None:
        for run_id in await self.supervisor.recover():
            record = await self._find(run_id)
            if record is not None:
                await self._notify(record, "interrupted", "interrupted")

    async def _find(self, run_id: str) -> RunRecord | None:
        for job in sorted(self.supervisor.job_ids()):
            found = await self._store.get(job, run_id)
            if found is not None:
                return found
        return None

    async def _notify(self, record: RunRecord, state: str, code: str | None) -> None:
        try:
            await self._send(record, state, code)
        except Exception:
            log.exception("job failure notice for run %s was not sent", record.run_id)

    async def _send(self, record: RunRecord, state: str, code: str | None) -> None:
        plan, capabilities = self._plan, self._capabilities
        channels = self._deployment.settings.get("channels")
        if not plan.alert_to or capabilities is None or channels is None:
            return
        spec = next(
            (c for c in parse_channels(channels) if NOTICE_TEMPLATE in c.templates),
            None,
        )
        if spec is None:
            return
        host = self._host
        scope = await host.open_scope(
            self._identities.batch_actor(),
            f"notice-{record.run_id}",
            deadline_monotonic=host.services.monotonic() + NOTICE_SECONDS,
        )
        try:
            channel = capabilities.build_notify(scope).channel(spec.id)
            values = {
                "job": record.job,
                "run": record.run_id,
                "state": state,
                "code": code or "",
            }
            for recipient in plan.alert_to:
                try:
                    await channel.send(
                        recipient,
                        NOTICE_TEMPLATE,
                        values,
                        key=f"job-failed:{record.run_id}",
                    )
                except Exception:
                    log.warning(
                        "job failure notice for run %s was not sent to one recipient",
                        record.run_id,
                    )
        finally:
            await host.close_scope(scope)

    async def run(self, interval: float) -> None:
        while True:
            try:
                await self.supervisor.tick()
            except Exception:
                log.exception("job scheduler tick failed")
            await asyncio.sleep(interval)
            try:
                await self.recover()
            except Exception:
                log.exception("job scheduler recovery failed")

    async def stop(self, task: asyncio.Task[None], drain: float) -> None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        try:
            await asyncio.wait_for(self.supervisor.drain(), drain)
        except TimeoutError:
            self.supervisor.abandon()


@asynccontextmanager
async def scheduling(
    deployment: Deployment,
    identities: DatabricksIdentities,
    provider: Execution,
    observations: Observations,
    bindings: DatabricksBindings | None,
    family: StoreFamily | None,
    *,
    interval: float = INTERVAL_SECONDS,
    drain: float = DRAIN_SECONDS,
) -> AsyncGenerator[Scheduler | None, None]:
    plan = deployment.jobs
    if plan is None or not plan.scheduled or family is None:
        yield None
        return
    config = replace(deployment.job_config, max_concurrency=plan.concurrency + 1)
    async with job_host(
        deployment,
        provider,
        observations,
        bindings,
        family,
        identities,
        config,
        stage=False,
    ) as (host, capabilities):
        scheduler = Scheduler(
            deployment, plan, host, identities, capabilities, run_store(family)
        )
        await scheduler.recover()
        task = asyncio.create_task(scheduler.run(interval))
        try:
            yield scheduler
        finally:
            await scheduler.stop(task, drain)
