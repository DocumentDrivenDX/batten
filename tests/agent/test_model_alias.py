"""SD-010 slice 1: agent model calls through a declared alias (CONTRACT-024 amendment)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any, Literal

import pytest
from agent_support import Frames
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor
from batten.hosting.databricks.identity import ForwardedCredentials, TokenVault
from batten.model import AliasBinding, AliasSpec, Budget, Spend, create_models
from batten.tether import AliasModel, TetherBackend, tether_actor
from tether.client import (
    Message,
    ModelAttemptDenied,
    ModelRequest,
    ModelResponse,
    RequestTags,
    TokenUsage,
)
from tether.models.testing import ScriptedModel

SECRET = "fabricated private prompt marker"


def reply(text: str = "Fabricated answer.") -> ModelResponse:
    return ModelResponse(
        content=text,
        finish_reason="stop",
        usage=TokenUsage(input_tokens=11, output_tokens=7),
    )


def request(
    subject: str = "alex", *, token: str | None = None, **changes: object
) -> ModelRequest:
    async def bearer() -> str | None:
        return token

    actor = tether_actor(Actor(subject, "cookie"), token=bearer)
    values: dict[str, object] = {
        "model": "assistant",
        "tags": RequestTags(
            session_id="s1",
            principal=subject,
            spec_id="desk-assistant",
            spec_version="0.1.0",
            turn_id="t1",
            model_call_id="m1",
        ),
        "system": SECRET,
        "messages": (Message(role="user", content=SECRET),),
        "max_output_tokens": 64,
        "credential": actor.credential,
    }
    values.update(changes)
    return ModelRequest.model_validate(values)


def alias_model(
    *script: ModelResponse,
    allowed: bool = True,
    tokens: int = 10_000,
    identity: Literal["application", "caller"] = "application",
    cap: int | None = None,
    port: ScriptedModel | None = None,
) -> tuple[AliasModel, Frames, ScriptedModel]:
    port = port or ScriptedModel(list(script))
    binding = ModelBindingConfig(
        {
            "assistant": AliasBinding(
                "fabricated-model",
                TetherBackend(port),
                Budget(tokens),
                identity,
            )
        },
        Spend(),
    )
    frames = Frames()

    async def guard(operation: str) -> bool:
        assert operation == "model:stream:assistant"
        return allowed

    specs = [AliasSpec("assistant", max_output_tokens=cap)]
    return AliasModel(binding, specs, frames, guard), frames, port


async def drain(model: AliasModel, value: ModelRequest) -> list[object]:
    return [item async for item in model.stream(value)]


async def test_refused_without_a_model_alias_grant_before_any_request() -> None:
    model, frames, port = alias_model(reply(), allowed=False)
    with pytest.raises(ModelAttemptDenied, match="permission_denied"):
        await drain(model, request())
    assert port.requests == []
    assert frames.items == [
        ("alex", "model:stream:assistant", "m1", "permission_denied", False)
    ]


async def test_charged_to_the_alias_budget_and_audited_without_text() -> None:
    model, frames, port = alias_model(reply())
    items = await drain(model, request())
    assert isinstance(items[-1], ModelResponse)
    assert isinstance(model.spend, Spend)
    assert model.spend.used("assistant", 86_400.0) == 18
    assert frames.items == [
        ("alex", "model:stream:assistant", "m1", "started", False),
        ("alex", "model:stream:assistant", "m1", "ok in=11 out=7", False),
    ]
    assert SECRET not in repr(frames.items)
    sent = port.requests[0]
    assert sent.model == "fabricated-model"
    assert sent.identity_mode == "application"


async def test_exhausted_budget_is_refused_before_the_request() -> None:
    model, frames, port = alias_model(reply(), tokens=20)
    with pytest.raises(ModelAttemptDenied, match="budget_exhausted"):
        await drain(model, request())
    assert port.requests == []
    assert frames.items[-1][3] == "budget_exhausted"


async def test_a_request_without_a_host_actor_is_refused() -> None:
    model, frames, _ = alias_model(reply())
    with pytest.raises(ModelAttemptDenied, match="permission_denied"):
        await drain(model, request(credential=None))
    forged = request()
    forged = forged.model_copy(
        update={"tags": forged.tags.model_copy(update={"principal": "sam"})}
    )
    with pytest.raises(ModelAttemptDenied, match="permission_denied"):
        await drain(model, forged)


async def test_caller_alias_needs_a_live_credential() -> None:
    model, _, port = alias_model(reply(), reply(), identity="caller")
    with pytest.raises(ModelAttemptDenied, match="permission_denied"):
        await drain(model, request(token=None))
    await drain(model, request(token="fabricated-token"))
    sent = port.requests[0]
    assert sent.identity_mode == "caller"


async def test_a_turn_cut_short_keeps_its_estimate() -> None:
    class Broken(ScriptedModel):
        answers = 0

        async def stream(self, request: ModelRequest) -> AsyncGenerator[Any, None]:
            for _ in range(self.answers):
                yield "partial"
            raise OSError("down")

    port = Broken([])
    model, _, _ = alias_model(port=port)
    spend = model.spend
    assert isinstance(spend, Spend)
    with pytest.raises(OSError):
        await drain(model, request())
    assert spend.used("assistant", 86_400.0) == 0  # nothing came back
    port.answers = 1
    with pytest.raises(OSError):
        await drain(model, request())
    assert spend.used("assistant", 86_400.0) > 64  # work was done, amount unknown


async def test_a_spend_store_that_is_down_refuses_the_turn() -> None:
    class Down(Spend):
        async def reserve(self, alias: str, tokens: int, budget: Budget) -> str | None:
            raise OSError("down")

    port = ScriptedModel([reply()])
    binding = ModelBindingConfig(
        {"assistant": AliasBinding("m", TetherBackend(port), Budget(10_000))}, Down()
    )

    async def guard(operation: str) -> bool:
        return True

    frames = Frames()
    model = AliasModel(binding, [AliasSpec("assistant")], frames, guard)
    with pytest.raises(ModelAttemptDenied, match="budget_unavailable"):
        await drain(model, request())
    assert port.requests == []
    assert [f[3] for f in frames.items] == ["budget_unavailable"]


async def test_a_caller_alias_sends_the_token_the_databricks_gate_holds() -> None:
    class Service(ScriptedModel):
        sent: list[str]

        async def stream(self, request: ModelRequest) -> AsyncGenerator[Any, None]:
            assert request.credential is not None
            self.sent.append(f"Bearer {await request.credential.authorization()}")
            async for item in super().stream(request):
                yield item

    port = Service([reply()])
    port.sent = []
    model, _, _ = alias_model(identity="caller", port=port)
    alex, sam = Actor("alex", "1@2"), Actor("sam", "3@4")
    credentials = ForwardedCredentials()

    def asked(actor: Actor) -> ModelRequest:
        tether = tether_actor(actor, token=credentials.source(actor))
        return request(actor.subject, credential=tether.credential)

    with TokenVault().hold(alex, "tok-alex"):
        await drain(model, asked(alex))
        assert port.sent == ["Bearer tok-alex"]
        with pytest.raises(ModelAttemptDenied, match="permission_denied"):
            await drain(model, asked(sam))
    # The request is over: nothing is sent, and nothing falls back to the application.
    with pytest.raises(ModelAttemptDenied, match="permission_denied"):
        await drain(model, asked(alex))
    assert len(port.requests) == 1


async def test_unknown_alias_is_refused() -> None:
    model, _, _ = alias_model(reply())
    with pytest.raises(ModelAttemptDenied, match="unknown_alias"):
        await drain(model, request(model="other"))


async def test_complete_and_structured_output_are_unchanged_on_a_tether_backend() -> (
    None
):
    port = ScriptedModel([reply("plain"), reply('{"ok": true}')])
    spend = Spend()
    models = create_models(
        (AliasSpec("assistant", structured=True),),
        {
            "assistant": AliasBinding(
                "fabricated-model", TetherBackend(port), Budget(10_000)
            )
        },
        spend,
        Actor("alex"),
    )
    plain = await models.alias("assistant").complete([
        {"role": "user", "content": "hi"}
    ])
    assert plain.text == "plain"
    assert (plain.usage.input_tokens, plain.usage.output_tokens) == (11, 7)
    structured = await models.alias("assistant").complete(
        [{"role": "user", "content": "hi"}],
        schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
    )
    assert structured.value == {"ok": True}


async def test_a_request_never_asks_for_more_than_the_declared_cap() -> None:
    model, _, port = alias_model(reply(), reply(), cap=32)
    await drain(model, request(max_output_tokens=4096))
    await drain(model, request(max_output_tokens=16))
    assert [r.max_output_tokens for r in port.requests] == [32, 16]


async def test_an_alias_without_a_declaration_is_unknown() -> None:
    port = ScriptedModel([reply()])
    binding = ModelBindingConfig(
        {"assistant": AliasBinding("m", TetherBackend(port), Budget(10_000))}, Spend()
    )

    async def guard(operation: str) -> bool:
        return True

    model = AliasModel(binding, [], Frames(), guard)
    with pytest.raises(ModelAttemptDenied, match="unknown_alias"):
        await drain(model, request())
    assert port.requests == []


@pytest.mark.parametrize("usage", [None, TokenUsage(input_tokens=0, output_tokens=0)])
async def test_a_call_whose_usage_is_not_reported_keeps_its_estimate(
    usage: TokenUsage | None,
) -> None:
    silent = reply().model_copy(update={"usage": usage})
    model, frames, _ = alias_model(silent)
    await drain(model, request())
    estimate = 2 * len(SECRET) // 4 + 1 + 64
    assert isinstance(model.spend, Spend)
    assert model.spend.used("assistant", 86_400.0) == estimate
    assert frames.items[-1][3] == "ok"
    port = ScriptedModel([silent])
    binding = AliasBinding("m", TetherBackend(port), Budget(10_000))
    spend = Spend()
    models = create_models(
        (AliasSpec("assistant"),), {"assistant": binding}, spend, Actor("alex")
    )
    done = await models.alias("assistant").complete([{"role": "user", "content": "hi"}])
    assert not done.usage.input_tokens and not done.usage.output_tokens
    assert spend.used("assistant", 86_400.0) == 1 + 1024
