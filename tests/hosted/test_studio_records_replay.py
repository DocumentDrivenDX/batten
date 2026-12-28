"""The studio's replays look up by key, its listings follow cursors, and the digest is the server's."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, cast

from batten.contracts import Actor, OperationCall, OperationOutcome
from studio_records.hooks import validated_save
from studio_records.operations import StudioRecords, derived

from tests.fixture_people import installed

PAGE = 50


class Port:
    def __init__(self, rows: dict[str, list[dict[str, str]]]) -> None:
        self.rows, self.written = rows, []

    async def prepare(self) -> None: ...

    async def aclose(self) -> None: ...

    async def execute(
        self,
        actor: Actor,
        operation: str,
        inputs: Mapping[str, object],
        *,
        key: str | None,
        phase: str,
        mutation: bool,
        cursor: str | None = None,
        size: int | None = None,
    ) -> Mapping[str, object]:
        if mutation:
            self.written.append(operation)
            return {
                "table": {
                    "status": "applied",
                    "receipt": {"effects": [{"integerToken": "1"}]},
                }
            }
        rows = self.rows.get(operation, [])
        start = int(cursor or 0)
        stop = start + (size or PAGE)
        more = str(stop) if stop < len(rows) and size is None else None
        return {"table": {"rows": rows[start:stop], "cursor": more}}


ANA = Actor("ana")


def machine(rows: dict[str, list[dict[str, str]]]) -> tuple[StudioRecords, Port]:
    port = Port(rows)
    return StudioRecords(cast(Any, port), installed({"studio_ana": "ana"})), port


async def test_listings_follow_cursors_past_the_first_page() -> None:
    teams = [{"team_id": f"{n:032d}", "team_name": "t"} for n in range(PAGE + 20)]
    records, _ = machine({"list_teams": teams})
    page = await records.invoke(OperationCall("studio_page", {}, ANA))
    assert len(cast(list[object], page.result["teams"])) == PAGE + 20


async def test_replays_are_found_by_key() -> None:
    call = OperationCall("create_team", {"name": "T"}, ANA, key="k")
    records, port = machine({"get_team": [{"team_id": derived(call, "team")}]})
    outcome = await records.invoke(call)
    assert (outcome.status, port.written) == ("succeeded", [])
    save = OperationCall(
        "save_version",
        {"app": "a", "summary": "s", "document": "{}"},
        ANA,
        key="k",
    )
    records, port = machine({"find_version": [{"ver_number": "000007"}]})
    outcome = await records.invoke(save)
    assert (outcome.result["version"], port.written) == (7, [])


async def test_the_digest_is_computed_and_a_mismatch_is_refused() -> None:
    document = json.dumps({
        "umf": "0.10.0",
        "id": "a",
        "vocabularies": {"umf.app": {"version": "0.1.0"}},
        "modules": [{"id": "app", "namespace": "studio.a", "elements": []}],
    })
    refused: list[object] = []

    async def proceed(
        inputs: Mapping[str, object] | None = None,
    ) -> OperationOutcome:
        refused.append(inputs)
        return OperationOutcome("succeeded", "k", {})

    def save(**extra: str) -> OperationCall:
        return OperationCall(
            "save_version", {"document": document, **extra}, ANA, key="k"
        )

    bad = await validated_save(save(sha256="0" * 64), cast(Any, None), proceed)
    canonical = json.dumps(json.loads(document), sort_keys=True, separators=(",", ":"))
    right = hashlib.sha256(canonical.encode()).hexdigest()
    ok = await validated_save(save(sha256=right), cast(Any, None), proceed)
    assert (bad.status, bad.code) == ("invalid", "sha256_mismatch")
    assert ok.status == "succeeded"
    assert cast(Mapping[str, object], refused[-1])["sha256"] == right
