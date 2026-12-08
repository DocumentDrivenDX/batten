import pytest
from batten.contracts import Actor
from batten.network.egress import EgressError
from batten.ontology import OntologyError, OntologySpec, create_ontology
from batten.ontology.arras_http import (
    ArrasHttpBackend,
    parse_arras_binding,
)
from stub_arras import StubArras, failure, reply

HOST = "arras.example.test"
TOKENS = {"tok-sam": "sam", "tok-ana": "ana"}
SETTINGS = {"host": HOST, "actions": {"place-order": "shop/place_order"}}
SAM, ANA, JOB = Actor("sam"), Actor("ana"), Actor("etl", kind="batch")


class Tokens:
    async def credential(self, actor):
        return {"sam": "tok-sam", "ana": "tok-ana"}.get(actor.subject)


class Gateway:
    async def token(self):
        return "gw-1"


def stub(**kwargs):
    return StubArras(
        TOKENS,
        {"sam": {"shop"}, "ana": set()},
        {"sam": {"shop/place_order"}},
        **kwargs,
    )


def backend(arras, settings=None, **kwargs):
    async def nap(seconds):
        arras.slept = getattr(arras, "slept", []) + [seconds]

    endpoint = parse_arras_binding({**SETTINGS, **(settings or {})})
    return ArrasHttpBackend(endpoint, Tokens(), arras, sleep=nap, **kwargs)


async def read(b, actor=SAM, **kwargs):
    return await b.read(
        actor,
        "shop",
        "select id from Order",
        {},
        **{"limit": 5, "consistency": "latest", **kwargs},
    )


async def test_a_read_is_the_persons_own_and_states_its_backend_and_position():
    arras = stub()
    rows = await read(backend(arras))
    assert rows.columns == ("id", "total") and rows.served_by == "memory"
    assert (rows.position, rows.consistency, rows.truncated) == (
        "pos-1",
        "latest",
        False,
    )
    request = arras.requests[0]
    assert (request["host"], request["target"]) == (HOST, "/api/operate/query")
    assert request["headers"]["authorization"] == "Bearer tok-sam"


async def test_one_person_never_sends_anothers_token():
    arras = stub()
    b = backend(arras)
    with pytest.raises(OntologyError) as refused:
        await read(b, ANA)
    assert refused.value.code == "permission_denied"
    assert arras.requests[-1]["headers"]["authorization"] == "Bearer tok-ana"


async def test_without_a_person_credential_nothing_is_sent():
    arras = stub()
    with pytest.raises(OntologyError) as refused:
        await read(backend(arras), JOB)
    assert refused.value.code == "permission_denied" and not arras.requests


async def test_the_limit_is_clamped_and_a_short_page_says_truncated():
    arras = stub()
    rows = await read(backend(arras, {"max_rows": 2}), limit=50)
    assert len(rows.rows) == 2 and rows.truncated
    assert b'"limit": 2' in arras.requests[0]["body"]


async def test_the_gateway_bearer_and_the_person_token_travel_in_two_headers():
    arras = stub(person_header="x-arras-person", scheme="", gateway="gw-1")
    settings = {
        "credential_header": "x-arras-person",
        "credential_scheme": "",
        "gateway_secret": "g",
    }
    rows = await read(backend(arras, settings, gateway=Gateway()))
    headers = arras.requests[0]["headers"]
    assert rows.rows and headers["Authorization"] == "Bearer gw-1"
    assert headers["x-arras-person"] == "tok-sam"


async def test_an_unavailable_gateway_sends_nothing_with_the_person_token():
    class NoGateway:
        async def token(self):
            return None

    arras = stub(person_header="x-arras-person", scheme="", gateway="gw-1")
    settings = {"credential_header": "x-arras-person", "gateway_secret": "g"}
    with pytest.raises(OntologyError) as down:
        await read(backend(arras, settings, gateway=NoGateway()))
    assert down.value.code == "unavailable" and not arras.requests


def test_a_gateway_and_its_secret_name_go_together_and_need_their_own_header():
    arras = stub()
    endpoint = parse_arras_binding(SETTINGS)
    with pytest.raises(ValueError):
        ArrasHttpBackend(endpoint, Tokens(), arras, gateway=Gateway())
    with pytest.raises(OntologyError):
        parse_arras_binding({**SETTINGS, "gateway_secret": "g"})


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (failure("Invalid", 400), "invalid_request"),
        (failure("Unsupported", 501), "invalid_request"),
        (failure("Refused", 403), "permission_denied"),
        (failure("PolicyRefused", 401), "permission_denied"),
        (failure("NotFound", 404), "permission_denied"),
        (failure("Conflict", 409), "precondition_failed"),
        (failure("NotYetCurrent", 409), "unavailable"),
        (failure("PreconditionFailed", 422), "precondition_failed"),
        (failure("Unavailable", 503), "unavailable"),
        (failure("Boom", 500), "unavailable"),
        (reply(418, {}), "unavailable"),
        (reply(302, {}, location="https://signin.example.test"), "unavailable"),
        (reply(200, ["not", "an", "object"]), "unavailable"),
        (reply(200, {"columns": [], "rows": []}), "unavailable"),
        (
            reply(
                200,
                {"columns": [{"name": "a"}], "rows": [], "freshness": {"backend": "m"}},
            ),
            "unavailable",
        ),
        (EgressError("egress_failed"), "unavailable"),
        (EgressError("egress_limit"), "unavailable"),
    ],
)
async def test_every_answer_maps_to_a_code_and_discloses_nothing(answer, code):
    arras = stub()
    arras.faults.extend([answer] * 2)
    with pytest.raises(OntologyError) as caught:
        await read(backend(arras))
    assert caught.value.code == code
    text = repr(caught.value) + str(caught.value)
    for secret in ("abc123", "tok-sam", "select", "signin"):
        assert secret not in text


async def test_a_truncated_body_is_unavailable_not_a_short_read():
    arras = stub()
    answer = reply(200, {})
    arras.faults.append(type(answer)(answer.status, answer.headers, answer.body, True))
    with pytest.raises(OntologyError) as caught:
        await read(backend(arras))
    assert caught.value.code == "unavailable"


async def test_a_read_retries_once_after_a_busy_answer_and_honours_retry_after():
    arras = stub()
    arras.faults.append(reply(429, {}, **{"Retry-After": "9"}))
    rows = await read(backend(arras))
    assert rows.rows and len(arras.requests) == 2 and arras.slept == [2.0]


async def test_a_read_retries_a_connect_failure_once_then_gives_up():
    arras = stub()
    arras.faults.extend([EgressError("egress_failed")] * 2)
    with pytest.raises(OntologyError):
        await read(backend(arras))
    assert len(arras.requests) == 2


async def test_an_oversized_statement_is_refused_before_any_request():
    arras = stub()
    with pytest.raises(OntologyError) as caught:
        await backend(arras).read(
            SAM, "shop", "x" * 4001, {}, limit=5, consistency="latest"
        )
    assert caught.value.code == "invalid_request" and not arras.requests


async def test_an_invoke_uses_the_mapped_module_and_action_and_replays_by_key():
    arras = stub()
    b = backend(arras)
    first = await b.invoke(SAM, "place-order", {"sku": "a"}, key="k1")
    again = await b.invoke(SAM, "place-order", {"sku": "a"}, key="k1")
    assert (first.created, first.token, first.replayed) == (1, "tok-1", False)
    assert again.replayed and first.extra == {"group": "g-1"}
    assert arras.requests[0]["target"] == "/api/operate/actions/shop/place_order/invoke"
    with pytest.raises(OntologyError) as reused:
        await b.invoke(SAM, "place-order", {"sku": "b"}, key="k1")
    assert reused.value.code == "precondition_failed"


async def test_an_invoke_needs_a_key_by_default_and_is_never_retried():
    arras = stub()
    b = backend(arras)
    with pytest.raises(OntologyError) as keyless:
        await b.invoke(SAM, "place-order", {}, key=None)
    assert keyless.value.code == "invalid_request" and not arras.requests
    arras.faults.append(EgressError("egress_limit"))
    with pytest.raises(OntologyError) as timed_out:
        await b.invoke(SAM, "place-order", {}, key="k2")
    assert timed_out.value.code == "unavailable" and len(arras.requests) == 1
    await backend(arras, {"require_invoke_key": False}).invoke(
        SAM, "place-order", {}, key=None
    )


async def test_an_action_the_binding_does_not_map_or_a_person_may_not_run_is_refused():
    arras = stub()
    b = backend(arras)
    with pytest.raises(OntologyError) as unmapped:
        await b.invoke(SAM, "cancel-order", {}, key="k")
    assert unmapped.value.code == "unknown_ontology_item" and not arras.requests
    with pytest.raises(OntologyError) as refused:
        await b.invoke(ANA, "place-order", {}, key="k")
    assert refused.value.code == "permission_denied"


async def test_a_closed_gate_stops_the_call_before_any_request():
    class Closed:
        async def check(self, operation):
            raise OntologyError("permission_denied")

        async def observe(self, operation, outcome, mutation):
            self.frame = (operation, outcome, mutation)

    arras, closed = stub(), Closed()
    spec = OntologySpec(frozenset({"shop"}), frozenset({"place-order"}))
    onto = create_ontology(spec, backend(arras), SAM, closed)
    with pytest.raises(OntologyError):
        await onto.invoke("place-order", {}, key="k")
    assert not arras.requests and closed.frame == (
        "ontology:invoke:place-order",
        "permission_denied",
        True,
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"host": "*.example.test"},
        {"host": "10.0.0.1"},
        {"host": "https://arras.example.test"},
        {"host": "arras.example.test:8443"},
        {"host": HOST, "base_path": "/a/../b"},
        {"host": HOST, "base_path": "api"},
        {"host": HOST, "base_path": "/a?x=1"},
        {"host": HOST, "unknown": 1},
        {"host": HOST, "timeout_ms": 60_000},
        {"host": HOST, "max_rows": 101},
        {"host": HOST, "max_in_flight": 0},
        {"host": HOST, "credential_header": "Cookie"},
        {"host": HOST, "credential_header": "x bad"},
        {"host": HOST, "require_invoke_key": "yes"},
        {"host": HOST, "actions": {"Bad Slug": "shop/a"}},
        {"host": HOST, "actions": {"ok": "no-module"}},
        {},
    ],
)
def test_a_bad_binding_is_refused(bad):
    with pytest.raises(OntologyError) as caught:
        parse_arras_binding(bad)
    assert caught.value.code == "invalid_requirement"


def test_a_good_binding_has_safe_defaults():
    endpoint = parse_arras_binding({"host": HOST})
    assert (endpoint.base_path, endpoint.timeout_ms, endpoint.require_invoke_key) == (
        "/api/operate",
        10_000,
        True,
    )
    assert repr(ArrasHttpBackend(endpoint, Tokens(), stub())) == "ArrasHttpBackend()"
