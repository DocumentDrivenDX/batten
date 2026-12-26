from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from batten.asgi import AppListing
from batten.contracts import ArtifactRef, Operation, OperationCall, OperationOutcome
from batten.hosting.local import LocalApplication, LocalRuntime, LocalSettings
from starlette.testclient import TestClient

ORIGIN = "http://127.0.0.1:8820"
JSON = {"origin": ORIGIN}
MODEL = Path(__file__).parents[2] / "examples/approval-desk/model/approval.umf.json"
GRANTS = [
    "inspect",
    "tables.list_requests",
    "tables.decide_request",
    "tables.unknown",
]


class Inspect:
    def __init__(self) -> None:
        self.seen: list[str] = []

    async def prepare(self) -> None:
        pass

    async def aclose(self) -> None:
        pass

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.seen.append(call.operation)
        return OperationOutcome("succeeded", "", {"answered_by": "application"})


def application(tmp_path: Path, execution: Inspect, name: str) -> LocalApplication:
    return LocalApplication(
        AppListing("fabricated", "Fabricated", "Fabricated table fixture", "icon.svg"),
        ArtifactRef("fabricated-app", "fabricated-digest"),
        MODEL,
        tmp_path,
        (Operation("inspect", False), Operation(name, False)),
        {"ana": {"profile": {}, "operations": GRANTS}},
        {"ana": "fixture_role"},
        {},
        {},
        lambda _tables, _subjects: execution,
    )


def runtime(tmp_path: Path, execution: Inspect) -> LocalRuntime:
    return LocalRuntime(
        application(tmp_path, execution, "inspect_more"),
        LocalSettings(tmp_path, 8820, 2, 10, 1024, 4, 60),
    )


def test_a_table_command_is_not_an_operation(tmp_path: Path) -> None:
    execution = Inspect()
    app = runtime(tmp_path, execution).app()
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 1)) as http:
        login = http.post("/api/local-session", json={"actor": "ana"}, headers=JSON)
        assert login.status_code == 200
        ran = http.post("/api/operations/inspect", json={"inputs": {}}, headers=JSON)
        assert (ran.status_code, ran.json()["result"]) == (
            200,
            {"answered_by": "application"},
        )
        refusals = [
            http.post(f"/api/operations/{name}", json={"inputs": {}}, headers=JSON)
            for name in (
                "list_requests",
                "tables.list_requests",
                "tables.decide_request",
                "tables.unknown",
            )
        ]
    assert [(r.status_code, r.json()["code"]) for r in refusals] == [
        (403, "not_admitted")
    ] * 4
    assert execution.seen == ["inspect"]


def test_an_operation_named_for_the_table_port_is_refused(tmp_path: Path) -> None:
    execution = Inspect()
    with pytest.raises(ValueError, match="has a name of the table port"):
        application(tmp_path, execution, "tables.list_requests")
    built = application(tmp_path, execution, "inspect_more")
    with pytest.raises(ValueError, match="has a name of the table port"):
        replace(built, operations=(Operation("tables.decide_request", True),))
