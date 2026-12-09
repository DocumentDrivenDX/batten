"""Jobs in table version 1: `job(id).start`, `job(id).runs`, and a run's `status`,
`cancel` and `record`.

A run crosses the protocol as `{job, run_id}`. Like a Python hook, which holds only the
`Run` objects `start` returned, a TypeScript hook can address only runs that `start`
returned during the same call (`start` with an existing `run_key` returns that run).
Any other reference is `unknown_run`."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime

from batten.capabilities import Context
from batten.jobs import Run, RunRecord

from ._args import fields, integer, mapping, text
from ._wire import Message, Refused

RUN = frozenset({"job", "run_id"})


def run_value(found: RunRecord) -> Message:
    return {
        name: value.isoformat() if isinstance(value, datetime) else value
        for name, value in asdict(found).items()
    }


class JobRuns:
    """The run handles one call has been given, keyed by job and run id."""

    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], Run] = {}

    def _run(self, raw: object) -> Run:
        args = fields(raw, RUN, frozenset())
        found = self._runs.get((text(args, "job"), text(args, "run_id")))
        if found is None:
            raise Refused("unknown_run")
        return found

    async def start(self, context: Context, raw: object) -> object:
        args = fields(raw, frozenset({"job", "inputs", "run_key"}), frozenset())
        ident = text(args, "job")
        run = (
            await context
            .jobs()
            .job(ident)
            .start(mapping(args, "inputs"), run_key=text(args, "run_key"))
        )
        self._runs[ident, run.run_id] = run
        return {"job": ident, "run_id": run.run_id}

    async def runs(self, context: Context, raw: object) -> object:
        args = fields(raw, frozenset({"job"}), frozenset({"limit"}))
        found = (
            await context.jobs().job(text(args, "job")).runs(integer(args, "limit", 20))
        )
        return [run_value(item) for item in found]

    async def status(self, context: Context, raw: object) -> object:
        return await self._run(raw).status()

    async def cancel(self, context: Context, raw: object) -> object:
        return run_value(await self._run(raw).cancel())

    async def record(self, context: Context, raw: object) -> object:
        return run_value(await self._run(raw).record())
