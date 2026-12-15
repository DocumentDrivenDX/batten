"""Client for `batten.model/1` (CONTRACT-024): an alias, a budget, no vendor in sight."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, TypeVar

from batten.contracts import Actor, outcome_of, recorded

from ._schema import supported, valid
from ._spend import Budget, SpendStore
from ._values import (
    DEFAULT_OUTPUT_TOKENS,
    MAX_MESSAGE_CHARS,
    MAX_MESSAGES,
    ROLES,
    AliasSpec,
    Completion,
    Message,
    ModelError,
    Reply,
    Request,
    Usage,
)

T = TypeVar("T")
LOG = logging.getLogger("batten.model")


class Backend(Protocol):
    """A model provider. It sees a request and returns text and token counts."""

    async def complete(self, request: Request) -> Reply: ...


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


@dataclass(frozen=True)
class AliasBinding:
    """Host choice: which model serves the alias, through which provider, within what budget.

    `identity` is the credential an agent model call sends (CONTRACT-024 amendment):
    `application`, the host's own, or `caller`, the signed-in person's, refused when the
    host holds none. The application never sets it."""

    model: str
    backend: Backend
    budget: Budget
    identity: Literal["application", "caller"] = "application"


def _messages(messages: object) -> tuple[Message, ...]:
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)):
        raise ModelError("invalid_request", "messages")
    if not 1 <= len(messages) <= MAX_MESSAGES:
        raise ModelError("invalid_request", "messages")
    found = []
    for item in messages:
        role = item.get("role") if isinstance(item, Mapping) else None
        text = item.get("content") if isinstance(item, Mapping) else None
        if role not in ROLES or not isinstance(text, str):
            raise ModelError("invalid_request", "message")
        if not text or len(text) > MAX_MESSAGE_CHARS:
            raise ModelError("invalid_request", "message")
        found.append(Message(str(role), text))
    return tuple(found)


async def settle_spend(
    spend: SpendStore, alias: str, reservation: str, tokens: int
) -> None:
    """Settle after the provider has answered: a store that fails now changes no outcome, and
    the estimate stays counted."""
    try:
        await spend.settle(alias, reservation, tokens)
    except Exception:
        LOG.warning("model.spend alias=%s outcome=settle_failed", alias)


def _json(text: str) -> object:
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        return json.loads(body)
    except ValueError:
        raise ModelError("invalid_output") from None


class Alias:
    def __init__(self, owner: Models, spec: AliasSpec) -> None:
        self._owner, self.spec = owner, spec

    async def complete(
        self,
        messages: Sequence[Mapping[str, str]],
        *,
        schema: Mapping[str, object] | None = None,
        max_tokens: int | None = None,
    ) -> Completion:
        """Complete `messages` (`{"role", "content"}`). With `schema`, the output must be JSON
        that validates against it; the alias must be declared `structured`."""
        return await self._owner.complete(self.spec, messages, schema, max_tokens)


class Models:
    def __init__(
        self,
        specs: Sequence[AliasSpec],
        bindings: Mapping[str, AliasBinding],
        spend: SpendStore,
        actor: Actor,
        authority: Authority | None = None,
    ) -> None:
        self._specs = {spec.id: spec for spec in specs}
        self._bindings, self._spend = bindings, spend
        self._actor, self._authority = actor, authority

    def alias(self, id: str) -> Alias:
        spec = self._specs.get(id)
        if spec is None or id not in self._bindings:
            raise ModelError("unknown_alias", id)
        return Alias(self, spec)

    async def complete(
        self,
        spec: AliasSpec,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, object] | None,
        max_tokens: int | None,
    ) -> Completion:
        found = _messages(messages)
        if schema is not None and (not spec.structured or not supported(schema)):
            raise ModelError("invalid_request", "schema")
        cap = spec.max_output_tokens or DEFAULT_OUTPUT_TOKENS
        if max_tokens is not None:
            if type(max_tokens) is not int or max_tokens < 1:
                raise ModelError("invalid_request", "max_tokens")
            cap = min(cap, max_tokens)
        tokens: list[Usage] = []

        # Audit: alias, actor, token counts and outcome; never prompt or output text.
        def outcome(error: BaseException | None) -> str:
            found = outcome_of(error)
            if not tokens:
                return found
            return f"{found} in={tokens[0].input_tokens} out={tokens[0].output_tokens}"

        return await recorded(
            self._authority,
            f"model:complete:{spec.id}",
            False,
            lambda: self._complete(spec, found, schema, cap, tokens),
            ModelError,
            outcome,
        )

    async def _complete(
        self,
        spec: AliasSpec,
        messages: tuple[Message, ...],
        schema: Mapping[str, object] | None,
        cap: int,
        tokens: list[Usage],
    ) -> Completion:
        binding = self._bindings[spec.id]
        if binding.identity == "caller":
            # Only an agent's turn carries a person's credential; never send it as the host.
            raise ModelError("permission_denied", spec.id)
        estimate = sum(len(m.content) for m in messages) // 4 + 1 + cap
        try:
            held = await self._spend.reserve(spec.id, estimate, binding.budget)
        except Exception:
            raise ModelError("unavailable", spec.id) from None
        if held is None:
            raise ModelError("budget_exhausted", spec.id)
        try:
            reply = await binding.backend.complete(
                Request(binding.model, messages, cap, schema)
            )
        except Exception as error:
            await settle_spend(self._spend, spec.id, held, 0)
            if isinstance(error, ModelError):
                raise
            raise ModelError("unavailable", spec.id) from None
        usage = Usage(reply.input_tokens, reply.output_tokens)
        tokens.append(usage)
        await settle_spend(
            self._spend, spec.id, held, usage.input_tokens + usage.output_tokens
        )
        if schema is None:
            return Completion(reply.text, usage)
        value = _json(reply.text)
        if not valid(value, schema):
            raise ModelError("invalid_output")
        return Completion(reply.text, usage, value)


class ModelContext(Protocol):
    def models(self) -> Models: ...


def alias(context: ModelContext, id: str) -> Alias:
    return context.models().alias(id)


def create_models(
    specs: Sequence[AliasSpec],
    bindings: Mapping[str, AliasBinding],
    spend: SpendStore,
    actor: Actor,
    authority: Authority | None = None,
) -> Models:
    return Models(specs, bindings, spend, actor, authority)
