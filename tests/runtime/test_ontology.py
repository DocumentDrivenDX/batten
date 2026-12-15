import pytest
from batten.capabilities import HostCapabilities, OntologyBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.ontology import OntologyError, parse_ontology
from batten.ontology.arras import ArrasBackend

SETTINGS = {"modules": ["shop"], "actions": ["place-order"]}


# Stand-ins named like the Arras types they mimic; the adapter reads names and attributes.
class Refused(Exception):
    pass


class Unavailable(Exception):
    pass


class Column:
    def __init__(self, name):
        self.name = name


class Position:
    value = "pos-7"


class Freshness:
    backend, as_of, consistency = "memory", Position(), "latest"


class Answer:
    columns = (Column("id"), Column("total"))
    rows = ({"id": "o1", "total": "10.00"},)
    truncated = False
    freshness = Freshness()


class Result:
    action, created, updated, deleted, linked, unlinked = "place-order", 1, 0, 0, 0, 0
    token, replayed = "tok-1", False


class Session:
    def __init__(self, user, fail=None):
        self.user, self.fail, self.seen = user, fail, []

    def query(self, module, sql, params, *, limit, consistency):
        self.seen.append(("query", self.user, module, limit, consistency))
        if self.fail:
            raise self.fail("secret detail: token abc123")
        return Answer()

    def invoke(self, action, inputs, *, idempotency_key):
        self.seen.append(("invoke", self.user, action, idempotency_key))
        return Result()


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status, mutation))


def build(session):
    gate, capture = Gate(), Capture()
    backend = ArrasBackend(lambda actor: session)
    caps = HostCapabilities(
        gate, capture, {"ontology": SETTINGS}, ontology=OntologyBindingConfig(backend)
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("alex"), "req-1", 10**9, "l")
    return caps.context(scope), gate, capture


async def test_read_states_freshness_and_runs_as_the_calling_person():
    session = Session("alex")
    context, _, capture = build(session)
    rows = await context.ontology().read("shop", "select id, total from Order", limit=5)
    assert rows.served_by == "memory" and rows.position == "pos-7"
    assert rows.consistency == "latest" and rows.columns == ("id", "total")
    assert session.seen == [("query", "alex", "shop", 5, "latest")]
    assert capture.frames == [
        ("alex", "ontology:read:shop", "started", False),
        ("alex", "ontology:read:shop", "ok", False),
    ]


async def test_invoke_is_declared_idempotent_and_audited_as_a_mutation():
    session = Session("alex")
    context, _, capture = build(session)
    receipt = await context.ontology().invoke("place-order", {"x": 1}, key="k1")
    assert (receipt.created, receipt.token) == (1, "tok-1")
    assert session.seen == [("invoke", "alex", "place-order", "k1")]
    assert capture.frames == [
        ("alex", "ontology:invoke:place-order", "started", True),
        ("alex", "ontology:invoke:place-order", "ok", True),
    ]


async def test_undeclared_items_and_bad_requests_never_reach_the_backend():
    session = Session("alex")
    onto = build(session)[0].ontology()
    with pytest.raises(OntologyError, match="unknown_ontology_item"):
        await onto.read("other", "select 1")
    with pytest.raises(OntologyError, match="unknown_ontology_item"):
        await onto.invoke("drop-all", {})
    for kwargs in ({"limit": 0}, {"limit": 5000}, {"consistency": "weird"}):
        with pytest.raises(OntologyError, match="invalid_request"):
            await onto.read("shop", "select 1", **kwargs)
    with pytest.raises(OntologyError, match="invalid_request"):
        await onto.read("shop", "  ")
    assert session.seen == []


@pytest.mark.parametrize(
    ("raised", "code"), [(Refused, "permission_denied"), (Unavailable, "unavailable")]
)
async def test_backend_errors_map_to_codes_without_leaking_detail(raised, code):
    context, _, capture = build(Session("alex", fail=raised))
    with pytest.raises(OntologyError) as error:
        await context.ontology().read("shop", "select 1")
    assert error.value.code == code
    assert "abc123" not in str(error.value) and "abc123" not in repr(capture.frames)
    assert capture.frames[-1][2] == code


async def test_closed_scope_is_refused_before_the_backend_is_called():
    session = Session("alex")
    context, gate, _ = build(session)
    gate.live = False
    with pytest.raises(OntologyError, match="permission_denied"):
        await context.ontology().read("shop", "select 1")
    assert session.seen == []


def test_admission_and_parsing():
    with pytest.raises(OntologyError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), {"ontology": SETTINGS})
    for bad in (
        {},
        {"modules": []},
        {"modules": ["Shop"]},
        {"modules": ["a"], "x": 1},
        {"modules": ["a"], "consistency": "eventual"},
    ):
        with pytest.raises(OntologyError, match="invalid_requirement"):
            parse_ontology(bad)
