import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from batten.capabilities import HostCapabilities, ModelBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.model import (
    AliasBinding,
    Budget,
    ModelError,
    Reply,
    Spend,
    alias,
    create_models,
    parse_aliases,
)
from batten.model.https import AnthropicBackend, ChatCompletionsBackend
from batten.network.egress import EgressError, RawResponse

SETTINGS = {
    "model": {
        "aliases": [
            {"id": "summarize", "max_output_tokens": 200},
            {"id": "extract", "structured": True},
        ]
    }
}


def wrong(value) -> Any:
    return value


USER = [{"role": "user", "content": "Summarize this invoice please"}]
SCHEMA = {
    "type": "object",
    "required": ["total"],
    "properties": {
        "total": {"type": "number"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status, mutation))


class Scripted:
    def __init__(self, *texts, fail=False, usage=(30, 12)):
        self.texts, self.requests, self.fail = list(texts), [], fail
        self.usage = usage

    async def complete(self, request):
        self.requests.append(request)
        if self.fail:
            raise OSError("down")
        return Reply(self.texts.pop(0), *self.usage)


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


def build(backend, tokens=10_000):
    clock, gate, capture = Clock(), Gate(), Capture()
    bind = AliasBinding("model-x", backend, Budget(tokens, 3600))
    caps = HostCapabilities(
        gate,
        capture,
        SETTINGS,
        model=ModelBindingConfig({"summarize": bind, "extract": bind}, Spend(clock)),
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("alex"), "req-1", 10**9, "l")
    return caps.context(scope), gate, capture, clock


async def test_complete_uses_the_hosts_model_and_audits_counts_not_text():
    backend = Scripted("A short summary")
    ctx, _, capture, _ = build(backend)
    done = await alias(ctx, "summarize").complete(USER)
    assert done.text == "A short summary" and (
        done.usage.input_tokens,
        done.usage.output_tokens,
    ) == (30, 12)
    (request,) = backend.requests
    assert request.model == "model-x" and request.max_output_tokens == 200
    assert capture.frames == [
        ("alex", "model:complete:summarize", "started", False),
        ("alex", "model:complete:summarize", "ok in=30 out=12", False),
    ]
    assert "invoice" not in repr(capture.frames)


async def test_structured_output_is_parsed_and_validated():
    ctx, _, capture, _ = build(
        Scripted(
            '```json\n{"total": 12.5, "tags": ["a"]}\n```', "not json", '{"total": "x"}'
        )
    )
    model = alias(ctx, "extract")
    done = await model.complete(USER, schema=SCHEMA)
    assert done.value == {"total": 12.5, "tags": ["a"]}
    for _ in range(2):
        with pytest.raises(ModelError, match="invalid_output"):
            await model.complete(USER, schema=SCHEMA)
    assert capture.frames[-1][2] == "invalid_output in=30 out=12"


async def test_schema_needs_a_structured_alias_and_a_supported_schema():
    ctx, *_ = build(Scripted("x"))
    with pytest.raises(ModelError, match="invalid_request"):
        await alias(ctx, "summarize").complete(USER, schema=SCHEMA)
    with pytest.raises(ModelError, match="invalid_request"):
        await alias(ctx, "extract").complete(USER, schema={"oneOf": []})


async def test_budget_exhaustion_is_a_refusal_and_resets_with_the_window():
    backend = Scripted("a", "b", "c")
    ctx, _, _, clock = build(backend, tokens=320)
    model = alias(ctx, "summarize")  # each call reserves about 200 output + input
    await model.complete(USER)  # spends 42
    with pytest.raises(ModelError, match="budget_exhausted"):
        await model.complete([
            {"role": "user", "content": "x" * 400}
        ])  # 100+200 + 42 > 300
    assert len(backend.requests) == 1
    clock.now += timedelta(seconds=3601)
    await model.complete([{"role": "user", "content": "x" * 400}])
    assert len(backend.requests) == 2
    assert (await model.complete(USER, max_tokens=50)).text == "c"
    assert backend.requests[-1].max_output_tokens == 50


@pytest.mark.parametrize(
    ("usage", "spent", "outcome"),
    [
        ((30, 12), 42, "ok in=30 out=12"),
        ((None, None), 208, "ok"),
        ((0, 0), 208, "ok"),
        ((30, None), 208, "ok in=30"),
        ((None, 900), 900, "ok out=900"),
    ],
)
async def test_a_call_whose_usage_is_not_reported_keeps_its_estimate(
    usage, spent, outcome
):
    """The estimate is 7 tokens of input, one more, and the output cap of 200."""
    ctx, _, capture, _ = build(Scripted("a", "b", usage=usage), tokens=spent + 207)
    model = alias(ctx, "summarize")
    done = await model.complete(USER)
    assert (done.usage.input_tokens, done.usage.output_tokens) == usage
    assert capture.frames[-1][2] == outcome
    with pytest.raises(ModelError, match="budget_exhausted"):  # one token short
        await model.complete(USER)
    ctx, *_ = build(Scripted("a", "b", usage=usage), tokens=spent + 208)
    await alias(ctx, "summarize").complete(USER)
    await alias(ctx, "summarize").complete(USER)


async def test_refusals_carry_stable_codes():
    ctx, gate, capture, _ = build(Scripted(), 10_000)
    with pytest.raises(ModelError, match="unknown_alias"):
        alias(ctx, "nope")
    model = alias(ctx, "summarize")
    for bad in (
        [],
        "hello",
        [{"role": "tool", "content": "x"}],
        [{"role": "user", "content": ""}],
        [{"role": "user"}],
        [{"role": "user", "content": "x" * 100_001}],
    ):
        with pytest.raises(ModelError, match="invalid_request"):
            await model.complete(wrong(bad))
    with pytest.raises(ModelError, match="invalid_request"):
        await model.complete(USER, max_tokens=0)
    down, *_ = build(Scripted(fail=True))
    with pytest.raises(ModelError, match="unavailable"):
        await alias(down, "summarize").complete(USER)
    gate.live = False
    with pytest.raises(ModelError, match="permission_denied"):
        await model.complete(USER)
    assert capture.frames[-1][2] == "permission_denied"


def test_declaration_and_admission():
    with pytest.raises(ModelError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS)
    partial = ModelBindingConfig({
        "summarize": AliasBinding("m", Scripted(), Budget(1))
    })
    with pytest.raises(ModelError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS, model=partial)
    for bad in (
        {},
        {"aliases": "x"},
        {"aliases": [{"id": "A"}]},
        {"aliases": [{"id": "a", "max_output_tokens": 0}]},
        {"aliases": [{"id": "a", "structured": "yes"}]},
        {"aliases": [{"id": "a", "extra": 1}]},
        {"aliases": [{"id": "a"}, {"id": "a"}]},
    ):
        with pytest.raises(ModelError, match="invalid_request"):
            parse_aliases(bad)


class Transport:
    def __init__(self, status=200, body=b"{}", raises=False):
        self.sent, self.status, self.body, self.raises = [], status, body, raises

    async def send(self, **kwargs):
        self.sent.append(kwargs)
        if self.raises:
            raise EgressError("egress_failed")
        return RawResponse(self.status, {}, self.body)


async def key():
    return "sk-test"


async def test_anthropic_backend_shapes_the_request_and_reads_the_reply():
    from batten.model import Message, Request

    reply = {
        "content": [{"type": "text", "text": "hi"}],
        "usage": {"input_tokens": 5, "output_tokens": 2},
    }
    transport = Transport(body=json.dumps(reply).encode())
    backend = AnthropicBackend(transport, key)
    out = await backend.complete(
        Request(
            "m", (Message("system", "be brief"), Message("user", "hello")), 100, SCHEMA
        )
    )
    assert (out.text, out.input_tokens, out.output_tokens) == ("hi", 5, 2)
    (sent,) = transport.sent
    assert (sent["host"], sent["target"]) == ("api.anthropic.com", "/v1/messages")
    assert sent["headers"]["x-api-key"] == "sk-test"
    body = json.loads(sent["body"])
    assert body["messages"] == [{"role": "user", "content": "hello"}]
    assert (
        body["max_tokens"] == 100
        and "be brief" in body["system"]
        and "JSON Schema" in body["system"]
    )


async def test_chat_completions_backend_and_failures():
    from batten.model import Message, Request

    reply = {
        "choices": [{"message": {"content": "yo"}}],
        "usage": {"prompt_tokens": 4, "completion_tokens": 1},
    }
    transport = Transport(body=json.dumps(reply).encode())
    backend = ChatCompletionsBackend(transport, "example.cloud", key)
    out = await backend.complete(Request("m", (Message("user", "hi"),), 10))
    assert (out.text, out.input_tokens) == ("yo", 4)
    assert transport.sent[0]["headers"]["Authorization"] == "Bearer sk-test"
    for bad in (
        Transport(status=500),
        Transport(body=b"nope"),
        Transport(body=b"[]"),
        Transport(raises=True),
    ):
        with pytest.raises(ModelError, match="unavailable"):
            await ChatCompletionsBackend(bad, "h", key).complete(
                Request("m", (Message("user", "hi"),), 10)
            )


async def test_calls_at_once_cannot_pass_the_budget_together():
    both = asyncio.Event()

    class Slow(Scripted):
        async def complete(self, request):
            await both.wait()
            return await super().complete(request)

    backend = Slow("a", "b")
    ctx, *_ = build(backend, tokens=320)  # one estimate fits, two do not
    model = alias(ctx, "summarize")
    first = asyncio.create_task(model.complete(USER))
    await asyncio.sleep(0)
    with pytest.raises(ModelError, match="budget_exhausted"):
        await model.complete(USER)
    both.set()
    assert (await first).text == "a"
    assert (await model.complete(USER)).text == "b"  # settled at 42, so there is room


async def test_a_failed_call_costs_nothing():
    backend = Scripted("a", fail=True)
    ctx, *_ = build(backend, tokens=320)
    model = alias(ctx, "summarize")
    for _ in range(3):
        with pytest.raises(ModelError, match="unavailable"):
            await model.complete(USER)
    backend.fail = False
    assert (await model.complete(USER)).text == "a"


async def test_a_spend_store_that_fails_stops_the_call_only_before_it_is_sent():
    class Store:
        lost = "reserve"

        async def reserve(self, alias, tokens, budget):
            if self.lost == "reserve":
                raise OSError("down")
            return "r"

        async def settle(self, alias, reservation, tokens):
            raise OSError("down")

    backend, store = Scripted("a"), Store()
    models = create_models(
        parse_aliases({"aliases": [{"id": "chat"}]}),
        {"chat": AliasBinding("model-x", backend, Budget(10_000))},
        store,
        Actor("alex"),
    )
    with pytest.raises(ModelError, match="unavailable"):
        await models.alias("chat").complete(USER)
    assert backend.requests == []
    store.lost = "settle"
    assert (await models.alias("chat").complete(USER)).text == "a"


async def test_an_alias_that_acts_as_the_person_is_for_agents_only():
    backend = Scripted("a")
    models = create_models(
        parse_aliases({"aliases": [{"id": "chat"}]}),
        {"chat": AliasBinding("m", backend, Budget(10_000), "caller")},
        Spend(),
        Actor("alex"),
    )
    with pytest.raises(ModelError, match="permission_denied"):
        await models.alias("chat").complete(USER)
    assert backend.requests == []


@pytest.mark.parametrize("usage", [{}, {"usage": None}, {"usage": {"total_tokens": 9}}])
async def test_an_https_reply_without_usage_says_so(usage):
    from batten.model import Message, Request

    request = Request("m", (Message("user", "hi"),), 10)
    body = {"content": [{"type": "text", "text": "hi"}], **usage}
    anthropic = AnthropicBackend(Transport(body=json.dumps(body).encode()), key)
    body = {"choices": [{"message": {"content": "hi"}}], **usage}
    chat = ChatCompletionsBackend(
        Transport(body=json.dumps(body).encode()), "models.example.com", key
    )
    for backend in (anthropic, chat):
        out = await backend.complete(request)
        assert (out.text, out.input_tokens, out.output_tokens) == ("hi", None, None)
