"""How many stored entries a turn may have on the Databricks host (CONTRACT-033 Store), on local
PostgreSQL 18 with a fabricated serving endpoint. Nothing here ran on a workspace."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx2 as httpx
import pytest
from agent_support import binding
from batten.hosting.databricks._agent_operator import AgentOperator
from batten.hosting.databricks._capabilities import DatabricksBindings
from test_databricks_agents import Endpoint, Person, Place, cohort, http, place

pytestmark = pytest.mark.integration
__all__ = ["cohort", "http", "place"]  # fixtures


class Busy(Endpoint):
    """An endpoint that asks for the tool three times in a turn before it answers."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked = 0
        for message in reversed(body["messages"]):
            if message["role"] == "user":
                break
            asked += message["role"] == "tool"
        if 0 < asked < 3:
            body["messages"].append({"role": "user", "content": "more"})
        return await super().handle_async_request(
            httpx.Request(
                request.method, request.url, headers=request.headers, json=body
            )
        )


def reading(place: Place, entries: int) -> DatabricksBindings:
    given = binding()
    limits = given.client_limits.model_copy(update={"max_lookup_entries": entries})
    return replace(
        place.bindings(), agents=AgentOperator(replace(given, client_limits=limits))
    )


async def test_the_operator_raises_how_many_entries_a_turn_may_have(
    place: Place, http: httpx.AsyncClient
) -> None:
    place.endpoint, ana = Busy(), Person(http, "ana")
    async with place.instance(reading(place, 100)) as one:
        session, turn = await ana.start(one)
        await ana.follow(one, session, "turn_ended")
        url = f"{one}/agent/sessions/{session}/turns/{turn}"
        # The turn did its work and is stored. Tether cannot read its result.
        refused = await http.get(url, headers=ana.headers)
        assert refused.status_code == 500 and refused.json()["code"] == "internal_error"
        assert len(place.worker.calls) == 3
    async with place.instance(reading(place, 2_000)) as two:
        assert (await ana.result(two, session, turn))["stop_reason"] == "final"
        sent = {"text": "Again", "request_id": "r2"}
        url = f"{two}/agent/sessions/{session}/turns"
        second = await ana.json("POST", url, sent)
        ended = await ana.result(two, session, second["turn_id"])
        assert ended["stop_reason"] == "final" and len(place.worker.calls) == 6
