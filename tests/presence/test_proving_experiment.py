"""SD-036 section 6: an agent holding the person's own signed-in session is refused on every
person-only call and on enrollment; the person, with a passkey, succeeds once."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest
from authenticator import SoftAuthenticator
from batten.agent import AgentError, ToolEntry, check_agents, parse_agents
from batten.asgi import LocalIdentities, create_app
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.presence import Presence, credential_ref, presence_routes
from batten.runtime import Host
from batten.tether import OperationTool, SessionRef, operation_tools, tether_actor
from presence_kit import APPLICATION, ORIGIN, RP, Records, presence_kit
from starlette.testclient import TestClient
from tether.client import ToolContext

PERSON = "user:reviewer@example.test"
PERSON_ONLY = ("approve", "attest", "roster_change")
OPERATIONS = (
    *(Operation(name, True, person_only=True) for name in PERSON_ONLY),
    Operation("draft", True),
)
INPUTS: dict[str, object] = {"document": "d-1", "digest": "cd" * 32}
JSON = {"origin": ORIGIN}


class Effects:
    def __init__(self) -> None:
        self.ran: list[str] = []

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.ran.append(call.operation)
        return OperationOutcome("succeeded", call.key or "x", {})

    async def aclose(self) -> None:
        return None


@dataclass
class Desk:
    client: TestClient
    host: Host
    presence: Presence
    records: Records
    effects: Effects
    identities: LocalIdentities

    def agent(self) -> TestClient:
        """A second client with nothing but the person's session cookie."""
        agent = TestClient(self.client.app, base_url=ORIGIN, client=("127.0.0.1", 2))
        agent.cookies.update(self.client.cookies)
        return agent

    def post(
        self, client: TestClient, path: str, body: dict[str, object]
    ) -> tuple[int, dict[str, object]]:
        response = client.post(path, json=body, headers=JSON)
        return response.status_code, cast(dict[str, object], response.json())


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    (tmp_path / "index.html").write_text("<h1>desk</h1>")
    presence, _, records, _ = presence_kit()
    effects = Effects()
    identities = LocalIdentities(
        {
            PERSON: {
                "operations": [*PERSON_ONLY, "draft"],
                "profile": {"name": "Reviewer"},
            }
        },
        max_sessions=8,
        ttl_seconds=600,
    )
    host = Host(
        HostConfig(ArtifactRef(APPLICATION, "digest"), OPERATIONS, 4, 2.0),
        HostServices(identities, records, effects, "owned", presence=presence),
    )
    app = create_app(
        host,
        identities,
        tmp_path,
        origin=ORIGIN,
        max_body_bytes=16_384,
        additional_routes=presence_routes(
            presence,
            lambda request: identities.resolve(request.cookies.get("batten_local")),
            host.operations,
        ),
    )
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 1)) as client:
        assert client.post(
            "/api/local-session", json={"actor": PERSON}, headers=JSON
        ).is_success
        yield Desk(client, host, presence, records, effects, identities)


def enroll(desk: Desk, client: TestClient) -> SoftAuthenticator:
    status, started = desk.post(client, "/api/presence/step-up", {})
    assert status == 200
    status, finished = desk.post(
        client,
        "/api/presence/step-up/finish",
        {"ticket": started["ticket"], "proof": desk.records.code(PERSON)},
    )
    assert status == 200
    grant = finished["grant"]
    _, options = desk.post(
        client, "/api/presence/registration-options", {"grant": grant}
    )
    authenticator = SoftAuthenticator(RP.id, ORIGIN)
    status, _ = desk.post(
        client,
        "/api/presence/register",
        {"grant": grant, "credential": authenticator.create(options)},
    )
    assert status == 200
    return authenticator


def signed(
    desk: Desk,
    client: TestClient,
    authenticator: SoftAuthenticator,
    operation: str,
    inputs: dict[str, object],
) -> dict[str, object]:
    status, options = desk.post(
        client, "/api/presence/challenge", {"operation": operation, "inputs": inputs}
    )
    assert status == 200
    return authenticator.get(options)


def invoke(
    desk: Desk,
    client: TestClient,
    operation: str,
    inputs: dict[str, object],
    presence: dict[str, object] | None = None,
) -> tuple[int, dict[str, object]]:
    body: dict[str, object] = {"inputs": inputs}
    if presence is not None:
        body["presence"] = presence
    return desk.post(client, f"/api/operations/{operation}", body)


def test_the_agent_is_refused_on_every_person_only_call_over_http(desk: Desk) -> None:
    passkey = enroll(desk, desk.client)
    agent = desk.agent()
    other_inputs = {**INPUTS, "digest": "ef" * 32}
    for operation in PERSON_ONLY:
        status, outcome = invoke(desk, agent, operation, INPUTS)
        assert (status, outcome["code"]) == (403, "presence_required")
        for_other_inputs = signed(desk, desk.client, passkey, operation, other_inputs)
        _, outcome = invoke(desk, agent, operation, INPUTS, for_other_inputs)
        assert outcome["code"] == "presence_invalid"
        another = "attest" if operation != "attest" else "approve"
        for_another = signed(desk, desk.client, passkey, another, INPUTS)
        _, outcome = invoke(desk, agent, operation, INPUTS, for_another)
        assert outcome["code"] == "presence_invalid"
        own_key = SoftAuthenticator(RP.id, ORIGIN)
        _, outcome = invoke(
            desk,
            agent,
            operation,
            INPUTS,
            own_key.get(
                desk.post(
                    agent,
                    "/api/presence/challenge",
                    {"operation": operation, "inputs": INPUTS},
                )[1]
            ),
        )
        assert outcome["code"] == "presence_invalid"
    assert desk.effects.ran == []
    assert desk.post(agent, "/api/operations/draft", {"inputs": INPUTS})[0] == 200


def test_a_spent_assertion_is_refused_and_the_person_succeeds_once(desk: Desk) -> None:
    passkey = enroll(desk, desk.client)
    assertion = signed(desk, desk.client, passkey, "approve", INPUTS)
    status, _ = invoke(desk, desk.client, "approve", INPUTS, assertion)
    assert status == 200 and desk.effects.ran == ["approve"]
    status, outcome = invoke(desk, desk.agent(), "approve", INPUTS, assertion)
    assert (status, outcome["code"]) == (403, "presence_invalid")
    assert desk.effects.ran == ["approve"]


def test_another_persons_passkey_does_not_sign_for_the_person(desk: Desk) -> None:
    enroll(desk, desk.client)
    agent_key = SoftAuthenticator(RP.id, ORIGIN)
    _, options = desk.post(
        desk.agent(),
        "/api/presence/challenge",
        {"operation": "approve", "inputs": INPUTS},
    )
    _, outcome = invoke(desk, desk.agent(), "approve", INPUTS, agent_key.get(options))
    assert outcome["code"] == "presence_invalid"
    assert desk.effects.ran == []


def test_the_agent_cannot_enroll_with_the_session_alone(desk: Desk) -> None:
    agent = desk.agent()
    authenticator = SoftAuthenticator(RP.id, ORIGIN)
    status, started = desk.post(agent, "/api/presence/step-up", {})
    assert status == 200
    for proof in ("000000", "guess", "AAAAAAAAAAAAAAAA"):
        status, _ = desk.post(
            agent,
            "/api/presence/step-up/finish",
            {"ticket": started["ticket"], "proof": proof},
        )
        assert status == 403
    for grant in ("A" * 43, "guessed-grant"):
        status, _ = desk.post(
            agent, "/api/presence/registration-options", {"grant": grant}
        )
        assert status in {400, 403}
        status, _ = desk.post(
            agent,
            "/api/presence/register",
            {
                "grant": grant,
                "credential": authenticator.create({"challenge": "AAAA"}),
            },
        )
        assert status in {400, 403}
    status, _ = desk.post(
        agent,
        "/api/presence/register",
        {"grant": "A" * 43, "credential": authenticator.create({"challenge": "AAAA"})},
    )
    assert status == 403
    assert desk.records.notices == []


def test_a_bearer_request_is_refused_by_every_presence_route(desk: Desk) -> None:
    agent = desk.agent()
    for path in (
        "step-up",
        "step-up/finish",
        "registration-options",
        "register",
        "challenge",
    ):
        response = agent.post(
            f"/api/presence/{path}",
            json={},
            headers={**JSON, "authorization": "Bearer fabricated-token"},
        )
        assert response.status_code == 403
    assert desk.records.codes == {}


def test_without_a_session_nothing_is_reachable(desk: Desk) -> None:
    stranger = TestClient(desk.client.app, base_url=ORIGIN, client=("127.0.0.1", 3))
    assert desk.post(stranger, "/api/presence/step-up", {})[0] == 403
    assert invoke(desk, stranger, "approve", INPUTS)[0] == 403


def test_a_person_only_operation_is_never_a_tether_tool(desk: Desk) -> None:
    entry = {
        "operation": "approve",
        "description": "Approve a fabricated candidate.",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    settings = {
        "agents": [
            {
                "id": "author-assistant",
                "version": "0.1.0",
                "title": "Author assistant",
                "instructions": "Draft only.",
                "alias": "assistant",
                "tools": [entry],
            }
        ]
    }
    agents = parse_agents(settings)
    with pytest.raises(AgentError) as admission:
        check_agents(agents, OPERATIONS, {"assistant"})
    assert admission.value.detail == "person_only"
    with pytest.raises(AgentError):
        operation_tools(agents, OPERATIONS, desk.host, APPLICATION)


async def test_a_tool_built_past_admission_is_refused_at_the_gate(
    desk: Desk,
) -> None:
    actor = desk.identities.resolve(desk.client.cookies.get("batten_local"))
    assert isinstance(actor, Actor)
    tool = OperationTool(
        desk.host,
        APPLICATION,
        ToolEntry("approve", "approve", "Approve.", {"type": "object"}),
        OPERATIONS[0],
    )
    context = ToolContext(
        actor=tether_actor(actor),
        invocation_id="fabricated-invocation",
        capabilities={SessionRef: SessionRef("session-1")},
        retrieve=lambda resource, fetch: fetch(),
    )
    text = await tool.run(context, tool.input_model.model_validate({}))
    assert text == "denied: presence_required"
    assert desk.effects.ran == []


def test_the_session_alone_cannot_run_an_effect_with_observe(desk: Desk) -> None:
    enroll(desk, desk.client)
    for operation in PERSON_ONLY:
        status, outcome = desk.post(
            desk.agent(),
            f"/api/operations/{operation}",
            {
                "inputs": INPUTS,
                "phase": "observe",
                "key": "0123456789abcdef0123456789abcdef",
            },
        )
        assert (status, outcome["code"]) == (403, "presence_required")
    assert desk.effects.ran == []


def test_a_challenge_is_only_for_a_person_only_operation(desk: Desk) -> None:
    enroll(desk, desk.client)
    for operation in ("draft", "unknown"):
        status, _ = desk.post(
            desk.client,
            "/api/presence/challenge",
            {"operation": operation, "inputs": INPUTS},
        )
        assert status == 403


def test_presence_must_be_an_object(desk: Desk) -> None:
    status, _ = desk.post(
        desk.client,
        "/api/operations/approve",
        {"inputs": INPUTS, "presence": "signed"},
    )
    assert status == 400
    assert desk.effects.ran == []


def test_a_refused_registration_is_403(desk: Desk) -> None:
    _, started = desk.post(desk.client, "/api/presence/step-up", {})
    _, finished = desk.post(
        desk.client,
        "/api/presence/step-up/finish",
        {"ticket": started["ticket"], "proof": desk.records.code(PERSON)},
    )
    grant = finished["grant"]
    _, options = desk.post(
        desk.client, "/api/presence/registration-options", {"grant": grant}
    )
    phished = SoftAuthenticator(RP.id, ORIGIN).create(
        options, origin="https://elsewhere.example.test"
    )
    status, body = desk.post(
        desk.client, "/api/presence/register", {"grant": grant, "credential": phished}
    )
    assert (status, body) == (403, {"code": "denied"})
    assert desk.records.coded("presence:enroll") == [("denied", "attestation_invalid")]


def test_an_admitted_decision_names_its_passkey_in_the_audit(desk: Desk) -> None:
    passkey = enroll(desk, desk.client)
    assertion = signed(desk, desk.client, passkey, "approve", INPUTS)
    assert invoke(desk, desk.client, "approve", INPUTS, assertion)[0] == 200
    succeeded = [
        d for d in desk.records.details if d[0] == "approve" and d[1] == "succeeded"
    ]
    assert len(succeeded) == 1
    attributes = succeeded[0][3]
    assert attributes["presence"] is True
    assert attributes["presence_credential"] == credential_ref(passkey.id)
