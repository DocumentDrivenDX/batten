"""Probes of the Databricks data-plane adapters, run from the operator's machine against the dev
workspace (profile `ashlar-dev`). `workspace_data_plane.py` creates the scratch resources and
calls these; every function takes a `Report` and records `ok` or `FAIL` lines. Fabricated data
only; nothing here deletes a resource it did not create."""

from __future__ import annotations

import asyncio
import base64
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from batten.governed import Delete, GovernedError, Insert, NamedRead, Select, Update
from batten.governed.databricks import DatabricksSql
from batten.governed.databricks._run import StatementRun
from batten.jobs import JobSpec, ScheduleSpec
from batten.jobs.databricks import DatabricksJobs, SdkFactories
from batten.secrets.databricks import DatabricksScopeSource
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound
from databricks.sdk.service import compute, jobs
from databricks.sdk.service.sql import StatementParameterListItem

PREFIX = "batten-test-"
Report = Callable[[str, bool, object], None]
DONE = ("succeeded", "failed", "cancelled", "timed_out")


async def secrets_probe(w: WorkspaceClient, scope: str, report: Report) -> None:
    value = "fabricated-" + base64.b32encode(os.urandom(6)).decode()
    w.secrets.put_secret(scope, "api-key", string_value=value)

    def get(name: str, key: str) -> str | None:
        try:
            return base64.b64decode(
                w.secrets.get_secret(name, key).value or ""
            ).decode()
        except NotFound:
            return None

    source = DatabricksScopeSource(scope, get)
    report("secrets: read a value", await source.read("api-key") == value, "")
    report("secrets: missing key is None", await source.read("nope") is None, "")
    gone = await DatabricksScopeSource("batten-test-no-such-scope", get).read("api-key")
    report(
        "secrets: a missing scope also reads as None (SDK NotFound)", gone is None, ""
    )
    w.secrets.delete_secret(scope, "api-key")
    report("secrets: deleted key is None", await source.read("api-key") is None, "")


def sql_probe(w: WorkspaceClient, warehouse: str, table: str, report: Report) -> None:
    def parameter(name: str, value: object) -> object:
        kind = "STRING"
        if isinstance(value, bool):
            kind = "BOOLEAN"
        elif isinstance(value, int):
            kind = "BIGINT"
        elif isinstance(value, float):
            kind = "DOUBLE"
        return StatementParameterListItem(
            name=name, value=None if value is None else str(value), type=kind
        )

    def ddl(statement: str) -> None:
        done = w.statement_execution.execute_statement(
            statement=statement, warehouse_id=warehouse, wait_timeout="50s"
        )
        status = done.status
        state = str(status.state) if status else ""
        report(
            f"sql: {statement.split('(')[0].strip()}",
            state.endswith("SUCCEEDED"),
            state,
        )

    sql = DatabricksSql(lambda _token: w.statement_execution, warehouse, parameter)

    async def run(operation):
        return await sql.execute("ignored", operation)

    async def steps() -> None:
        columns = ("id", "qty", "price", "active", "note")
        one = await run(
            Insert(
                table,
                {"id": "a1", "qty": 3, "price": 2.5, "active": True, "note": None},
            )
        )
        report("sql: insert", one.affected == 1, one.affected)
        await run(
            Insert(
                table,
                {"id": "b2", "qty": 7, "price": 0.1, "active": False, "note": "hi"},
            )
        )
        got = await run(Select(table, columns, {"qty": 3}))
        report(
            "sql: select by equality, typed cells",
            got.rows == (("a1", 3, 2.5, True, None),),
            got.rows,
        )
        nulls = await run(Select(table, ("id",), {"note": None}))
        report("sql: IS NULL filter", nulls.rows == (("a1",),), nulls.rows)
        changed = await run(Update(table, {"qty": 9, "note": "x"}, {"id": "a1"}))
        after = await run(Select(table, ("qty", "note"), {"id": "a1"}))
        report(
            "sql: update",
            changed.affected == 1 and after.rows == ((9, "x"),),
            after.rows,
        )
        trick = await run(Select(table, ("id",), {"id": "x' OR '1'='1"}))
        report("sql: a quote in a value is a value", trick.rows == (), trick.rows)
        removed = await run(Delete(table, {"id": "b2"}))
        report("sql: delete", removed.affected == 1, removed.affected)
        try:
            await run(Select(table + "_missing", ("id",), {}))
            report("sql: a missing table is `unavailable`", False, "no error")
        except GovernedError as error:
            report(
                "sql: a missing table is `unavailable`",
                error.code == "unavailable",
                error.code,
            )

    ddl(
        f"CREATE TABLE {table} (id STRING, qty BIGINT, price DOUBLE, active BOOLEAN, note STRING)"
    )
    asyncio.run(steps())


class Watched:
    """The statement API, remembering what was asked of it."""

    def __init__(self, api: object) -> None:
        self._api, self.calls, self.ids = api, [], []

    def __getattr__(self, name: str) -> Callable[..., object]:
        real = getattr(self._api, name)

        def call(*args: object, **given: object) -> object:
            self.calls.append(name)
            found = real(*args, **given)
            if name == "execute_statement":
                self.ids.append(found.statement_id)
            return found

        return call


def slow_sql_probe(
    w: WorkspaceClient, warehouse: str, table: str, report: Report
) -> None:
    """Statements that outlast the first request, the time limit, and one result chunk.
    Fabricated rows from `range`; `table` has the columns `sql_probe` gave it."""
    api = Watched(w.statement_execution)
    work = "sha2(repeat(cast(r.id AS STRING), 200), 512)"

    def sql(seconds: float) -> DatabricksSql:
        return DatabricksSql(
            lambda _token: api,
            warehouse,
            lambda n, v: StatementParameterListItem(name=n, value=str(v)),
            timeout_seconds=seconds,
        )

    def read(text: str, limit: int = 1) -> NamedRead:
        return NamedRead(text, (), {}, limit)

    def rows() -> int:
        found = w.statement_execution.execute_statement(
            statement=f"SELECT count(*) FROM {table}",
            warehouse_id=warehouse,
            wait_timeout="50s",
        )
        data = found.result.data_array if found.result else None
        return int((data or [["-1"]])[0][0])

    def ended() -> str:
        for _ in range(20):
            status = w.statement_execution.get_statement(api.ids[-1]).status
            state = str(status.state.value) if status and status.state else ""
            if state not in {"PENDING", "RUNNING"}:
                return state
            time.sleep(1)
        return "RUNNING"

    async def steps() -> None:
        slow = f"SELECT max({work}) AS m FROM range(0, 60000000) AS r"
        got = await sql(120).execute("ignored", read(slow))
        polls = api.calls.count("get_statement")
        report("slow sql: polled to its end", polls > 0 and len(got.rows) == 1, polls)

        endless = f"SELECT max({work}) AS m FROM range(0, 600000000000) AS r"
        try:
            await sql(7).execute("ignored", read(endless))
            report("slow sql: a read past its time", False, "no error")
        except GovernedError as error:
            report(
                "slow sql: a read past its time is cancelled and `unavailable`",
                error.code == "unavailable" and ended() == "CANCELED",
                error.code,
            )

        before = rows()
        run = StatementRun(api, True, 7)
        try:
            await run.finished(
                statement=f"INSERT INTO {table} SELECT {work}, r.id, 0.0, true, null"
                " FROM range(0, 600000000000) AS r",
                warehouse_id=warehouse,
                wait_timeout="5s",
            )
            report("slow sql: a write past its time", False, "no error")
        except GovernedError as error:
            report(
                "slow sql: a write past its time is cancelled and `uncertain`",
                error.code == "uncertain" and ended() == "CANCELED",
                error.code,
            )
        report("slow sql: that write changed nothing", rows() == before, rows())

        api.calls.clear()
        wide = "SELECT r.id AS id, repeat('x', 20000) AS note FROM range(0, 1000) AS r"
        big = await sql(120).execute("ignored", read(wide, 1000))
        chunks = api.calls.count("get_statement_result_chunk_n")
        whole = len(big.rows) == 1000 and {r[0] for r in big.rows} == set(range(1000))
        report("slow sql: every chunk is read", whole and chunks > 0, chunks)

    asyncio.run(steps())


def declared_jobs(
    w: WorkspaceClient, prefix: str, entry: str
) -> tuple[DatabricksJobs, JobSpec, JobSpec]:
    env = [
        jobs.JobEnvironment(
            environment_key="serverless",
            spec=compute.Environment(environment_version="3"),
        )
    ]

    def task_for(name: str, function: str) -> object:
        file = "sleep.py" if name.endswith(".slow") else "entry.py"
        return jobs.Task(
            task_key="run",
            environment_key="serverless",
            spark_python_task=jobs.SparkPythonTask(
                python_file=f"{entry}/{file}",
                parameters=[
                    f"{{{{job.parameters.{n}}}}}"
                    for n in ("function", "inputs", "run_key", "started_by")
                ],
            ),
        )

    quick, slow = (
        JobSpec("quick", "run-quick", timeout_ms=600_000),
        JobSpec("slow", "run-slow", timeout_ms=600_000),
    )
    schedule = ScheduleSpec("every5", "run-quick", "*/5 * * * *", "UTC")
    backend = DatabricksJobs(
        w.jobs,
        SdkFactories(jobs, task_for),
        prefix,
        [quick, slow],
        [schedule],
        job_settings={"environments": env},
    )
    return backend, quick, slow


async def wait_for(backend: DatabricksJobs, job: str, run_id: str, seconds: int = 300):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        record = await backend.get(job, run_id)
        if record is not None and record.state in DONE:
            return record
        await asyncio.sleep(5)
    return await backend.get(job, run_id)


async def jobs_probe(
    w: WorkspaceClient, prefix: str, entry: str, report: Report
) -> None:
    backend, quick, slow = declared_jobs(w, prefix, entry)
    ids = await backend.declare()
    report(
        "jobs: declare creates a job per spec and schedule", len(ids) == 3, sorted(ids)
    )
    report(
        "jobs: declare again resets the same jobs", await backend.declare() == ids, ""
    )
    first = await backend.start(quick, "key-1", {"a": 1}, "user:fabricated")
    again = await backend.start(quick, "key-1", {"a": 1}, "user:fabricated")
    report(
        "jobs: the idempotency token returns the same run",
        first.run_id == again.run_id,
        first.run_id,
    )
    done = await wait_for(backend, "quick", first.run_id)
    report(
        "jobs: a serverless python run succeeds",
        done is not None and done.state == "succeeded",
        done and done.state,
    )
    report(
        "jobs: a run read back keeps its key and starter",
        done is not None
        and (done.run_key, done.started_by) == ("key-1", "user:fabricated"),
        done and (done.run_key, done.started_by),
    )
    job = w.jobs.get(ids[f"{prefix}.job.quick"])
    report(
        "jobs: the job runs as its creator",
        job.run_as_user_name == job.creator_user_name,
        job.run_as_user_name,
    )
    await backend.set_paused("every5", True)
    paused = (await backend.schedule_state("every5")).paused
    await backend.set_paused("every5", False)
    report(
        "jobs: pause and resume a cron schedule",
        paused and not (await backend.schedule_state("every5")).paused,
        "",
    )
    running = await backend.start(slow, "slow-1", {}, "user:fabricated")
    await asyncio.sleep(25)
    await backend.cancel("slow", running.run_id)
    cancelled = await wait_for(backend, "slow", running.run_id, 120)
    report(
        "jobs: cancel ends a running run as cancelled",
        cancelled is not None and cancelled.state == "cancelled",
        cancelled and cancelled.code,
    )
    missing = (
        1  # run ids on a workspace are large; the platform answers this one NotFound
    )
    try:
        w.jobs.get_run(missing)
        platform_says_missing = False
    except NotFound:
        platform_says_missing = True
    report(
        "jobs: an unknown run is None, not an error (the platform raises NotFound)",
        platform_says_missing
        and await backend.get("slow", str(missing)) is None
        and await backend.cancel("slow", str(missing)) is None,
        "",
    )
    fired = await backend.schedule_runs("every5", 5)
    for _ in range(70):  # a */5 schedule fires within five minutes
        if fired:
            break
        await asyncio.sleep(5)
        fired = await backend.schedule_runs("every5", 5)
    report(
        "jobs: the */5 schedule fired a run that started",
        bool(fired) and fired[0].state in {"running", "succeeded"},
        [(r.state, r.origin) for r in fired],
    )


def files_probe(w: WorkspaceClient, volume_root: str, report: Report) -> None:
    """What Files API 2.0 does with the conditions the adapter refuses: `If-None-Match` is
    ignored, and `overwrite=false` is an atomic create-only (one winner among concurrent writes)."""
    base = f"{w.config.host}/api/2.0/fs/files{volume_root}/{PREFIX}raw"

    def put(
        name: str, body: bytes, query: str, headers: dict[str, str] | None = None
    ) -> int:
        request = urllib.request.Request(
            f"{base}/{name}?{query}",
            data=body,
            method="PUT",
            headers={**w.config.authenticate(), **(headers or {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                return int(reply.status)
        except urllib.error.HTTPError as error:
            return int(error.code)

    put("a.txt", b"one", "overwrite=true")
    code = put("a.txt", b"two", "overwrite=true", {"If-None-Match": "*"})
    report(
        "files 2.0: If-None-Match is ignored (the overwrite succeeds)",
        code in (200, 204),
        code,
    )
    with ThreadPoolExecutor(8) as pool:
        codes = sorted(
            pool.map(
                lambda n: put("race.txt", f"w{n}".encode(), "overwrite=false"), range(8)
            )
        )
    report(
        "files 2.0: overwrite=false is an atomic create-only (one winner of eight, the rest 409)",
        sum(c in (200, 204) for c in codes) == 1 and codes.count(409) == 7,
        codes,
    )


def run_as_probe(w: WorkspaceClient, app: str, prefix: str, report: Report) -> None:
    """The platform's answer to `run_as` an app's service principal without its user role."""
    principal = w.apps.get(app).service_principal_client_id
    try:
        w.jobs.create(
            name=f"{prefix}.job.runas",
            run_as=jobs.JobRunAs(service_principal_name=principal),
            tasks=[
                jobs.Task(
                    task_key="t",
                    spark_python_task=jobs.SparkPythonTask(
                        python_file="/Workspace/none.py"
                    ),
                    environment_key="e",
                )
            ],
            environments=[
                jobs.JobEnvironment(
                    environment_key="e",
                    spec=compute.Environment(environment_version="3"),
                )
            ],
        )
        report(
            "jobs: run_as a service principal is refused", False, "the job was created"
        )
    except Exception as error:
        report(
            "jobs: run_as a service principal is refused without servicePrincipal.user",
            "servicePrincipal.user" in str(error),
            type(error).__name__,
        )
