"""An embedded host's agent session about one resource, on local PostgreSQL 18 with a
fabricated serving endpoint. Nothing here ran on a workspace."""

from __future__ import annotations

from dataclasses import replace

import httpx2 as httpx
import pytest
from agent_support import binding
from batten.contracts import Actor as HostActor
from batten.hosting.databricks._agent_operator import AgentOperator
from batten.tether import AgentRequest
from starlette.requests import Request
from test_databricks_agents import (
    Person,
    Place,
    cohort,
    http,
    place,
)

pytestmark = pytest.mark.integration
__all__ = ["cohort", "http", "place"]  # fixtures


async def test_an_application_route_starts_a_session_about_one_resource(
    place: Place, http: httpx.AsyncClient
) -> None:
    """The application sets the scope from its own route; the browser's routes cannot."""
    seen: list[AgentRequest] = []

    async def authorize(request: AgentRequest) -> bool:
        seen.append(request)
        return True

    bindings = replace(
        place.bindings(), agents=AgentOperator(binding(), authorize=authorize)
    )
    ana = Person(http, "ana")
    async with place.instance(bindings) as one:
        person = HostActor("user:ana@example.org", "1@456")
        request = Request({"type": "http", "state": {"actor": person}})
        session = await place.hosts[-1].start_session(
            request, "helper", {"workspace": ["A"]}
        )
        made = {"request_id": "c9", "spec": "helper"}
        claimed = {**made, "settings": {"held": {"workspace": ["B"]}}}
        refused = await http.post(
            f"{one}/agent/sessions", json=claimed, headers=ana.headers
        )
        assert refused.status_code in {403, 422}
        seen.clear()
        sent = {"text": "Note it", "request_id": "r9"}
        turn = await ana.json("POST", f"{one}/agent/sessions/{session}/turns", sent)
        ended = await ana.result(one, session, turn["turn_id"])
    assert ended["stop_reason"] == "final"
    assert {r.action for r in seen} >= {"read_session", "call_model", "dispatch"}
    assert all(
        r.session_id == session and r.held == {"workspace": ("A",)} for r in seen
    )
