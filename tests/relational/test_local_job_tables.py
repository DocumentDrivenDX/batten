"""A local job reads and writes real tables as its declared subject (docs: jobs.md).

The run's actor is of kind `batch` and names a person of the application, so the tables
apply that person's own row rules. It is not the application's batch actor."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from batten.asgi import AppListing
from batten.contracts import Actor, ArtifactRef, Operation, OperationCall
from batten.contracts import OperationOutcome as Outcome
from batten.hosting.local import LocalApplication, LocalRuntime, LocalSettings
from batten.jobs import job
from batten.tables.execution import TableExecution
from row_rule_library import MEMBERSHIPS, PEOPLE, batch, seed
from row_rule_model import CONFIGURATION, model

pytestmark = pytest.mark.integration

ARTIFACT = ArtifactRef("library", "digest")
COMMANDS = (Operation("list_document", False), Operation("retitle_document", True))
# A job's function name takes no underscore, so the application names its own operations.
FUNCTIONS = {"read-shelf": "list_document", "retitle": "retitle_document"}
OPERATIONS = (Operation("read-shelf", False), Operation("retitle", True))
JOBS = {"jobs": [{"id": name, "function": name} for name in FUNCTIONS]}


class Functions(TableExecution):
    """Each function runs one table command as the run's actor. Keeps every answer."""

    def __init__(self, tables, operations, answers: list[tuple[Actor, Outcome]]):
        super().__init__(tables, operations)
        self.answers = answers

    async def invoke(self, call: OperationCall) -> Outcome:
        command = FUNCTIONS[call.operation]
        key = call.key if command == "retitle_document" else None  # a read takes none
        outcome = await super().invoke(replace(call, operation=command, key=key))
        self.answers.append((call.actor, outcome))
        return outcome


def library(tmp_path: Path, answers: list[tuple[Actor, Outcome]]) -> LocalApplication:
    assets, source = tmp_path / "assets", tmp_path / "library.umf.json"
    assets.mkdir()
    (assets / "index.html").write_text("<h1>library</h1>")
    (assets / "library.svg").write_text("<svg/>")
    source.write_text(json.dumps(model()))
    granted = {
        "profile": {},
        "operations": [*FUNCTIONS, *(f"tables.{name}" for name in FUNCTIONS.values())],
    }
    return LocalApplication(
        AppListing("library", "Library", "Fabricated library", "library.svg"),
        ARTIFACT,
        source,
        assets,
        OPERATIONS,
        dict.fromkeys(PEOPLE, granted),
        PEOPLE,
        MEMBERSHIPS,
        CONFIGURATION,
        lambda tables, subjects: Functions(tables, COMMANDS, answers),
        capability_settings=JOBS,
        job_subject="blake",
    )


async def test_a_job_reads_and_writes_tables_as_its_subject(tmp_path: Path) -> None:
    answers: list[tuple[Actor, Outcome]] = []
    local = LocalRuntime(
        library(tmp_path, answers),
        LocalSettings(tmp_path / "data", 8820, 4, 60.0, 16384, 16, 600.0),
    )
    await local.initialize()
    await local.open()
    try:
        await local.host.start()
        assert await local.host.admit(ARTIFACT)
        assert local.jobs is not None
        admin = local.tables.server.get_uri()
        seed(admin)

        async def run(
            name: str, inputs: Mapping[str, object]
        ) -> tuple[str, str | None]:
            # Alex asks for the run; it still acts as the job's subject.
            scope = await local.host.open_scope(Actor("alex"), f"ask-{name}")
            try:
                context = local.capabilities.context(scope)
                started = await job(context, name).start(inputs, run_key=name)
                assert local.jobs is not None
                await local.jobs.tick()
                await local.jobs.supervisor.drain()
                record = await started.record()
                return record.state, record.code
            finally:
                await local.host.close_scope(scope)

        assert await run("read-shelf", {}) == ("succeeded", None)
        actor, outcome = answers.pop()
        assert (actor.subject, actor.kind) == ("blake", "batch")
        rows = outcome.result["rows"]
        assert isinstance(rows, list)
        # Blake's rows: alex, who asked, may also read `plan`.
        assert [row["doc_id"] for row in rows] == ["guide"]

        title = {"doc_id": {"string": "guide"}, "doc_title": {"string": "Revised"}}
        assert await run("retitle", title) == ("succeeded", None)
        with batch(admin) as db:
            assert db.execute(
                "SELECT doc_title FROM library_app.document WHERE doc_id = 'guide'"
            ).fetchone() == ("Revised",)
    finally:
        await local.aclose()
