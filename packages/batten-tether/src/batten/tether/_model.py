"""Tether's model port served through a declared `batten.model` alias (CONTRACT-024 amendment).

Every agent model call passes the alias's ledger grant, its budget and the host's audit, and
sends the identity the alias binding names. The wire adapter is Tether's own (or a scripted
double), wrapped; batten adds no model client of its own.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import aclosing

from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor as HostActor
from batten.contracts import outgoing_traceparent
from batten.model import (
    DEFAULT_OUTPUT_TOKENS,
    AliasBinding,
    AliasSpec,
    ModelError,
    Reply,
    Request,
    SpendStore,
    Usage,
    settle_spend,
)

from tether.client import (
    AttemptIdentity,
    Message,
    ModelAttemptDenied,
    ModelPort,
    ModelRequest,
    ModelResponse,
    RequestTags,
    StreamItem,
    TokenUsage,
)

from ._ahead import read_ahead
from ._identity import HostCredential
from ._span import AgentCall, Attributes, CallSpan, Capture, described

Guard = Callable[[str], Awaitable[bool]]
JSON_ONLY = "Reply with only a JSON value that matches this JSON Schema: "


class TetherBackend:
    """A `batten.model.Backend` served by a Tether `ModelPort`.

    Bind it as an alias's backend in `ModelBindingConfig`: agents stream through the port,
    and `Alias.complete` (including structured output) keeps working for the same alias."""

    def __init__(self, port: ModelPort) -> None:
        self.port = port

    async def complete(self, request: Request) -> Reply:
        system = [m.content for m in request.messages if m.role == "system"]
        if request.schema is not None:
            system.append(JSON_ONLY + json.dumps(request.schema))
        call = uuid.uuid4().hex
        wire = ModelRequest(
            model=request.model,
            tags=RequestTags(
                session_id="batten-complete",
                principal="application",
                spec_id="batten.model",
                spec_version="1",
                turn_id=call,
                model_call_id=call,
            ),
            system="\n\n".join(system),
            messages=tuple(
                Message(
                    role="assistant" if m.role == "assistant" else "user",
                    content=m.content,
                )
                for m in request.messages
                if m.role != "system"
            ),
            identity_mode="application",
            max_output_tokens=request.max_output_tokens,
            attempts=_Attempts(call),
            traceparent=outgoing_traceparent(),
        )
        final: ModelResponse | None = None
        async for item in self.port.stream(wire):
            if isinstance(item, ModelResponse):
                final = item
        if final is None:
            raise ModelError("unavailable")
        usage = final.usage
        return Reply(
            final.content,
            usage.input_tokens if usage else None,
            usage.output_tokens if usage else None,
        )


def _usage(reported: TokenUsage) -> Usage:
    return Usage(reported.input_tokens, reported.output_tokens)


def _stands(ended: BaseException | None) -> bool:
    """Whether a call's ending reaches the caller even if it could not be recorded: a refusal
    keeps its own reason, and a cancelled or closed stream stays so. A finished or failed call
    becomes `audit_unavailable`."""
    return isinstance(ended, ModelAttemptDenied) or (
        ended is not None and not isinstance(ended, Exception)
    )


class _Attempts:
    """Tether's adapters send nothing without an attempt recorder, which a session's journal
    is. `complete` has no session: the alias's own frame is its record."""

    def __init__(self, call: str) -> None:
        self._call = call

    async def reserve(self) -> AttemptIdentity:
        return AttemptIdentity(
            session_id="batten-complete",
            turn_id=self._call,
            model_call_id=self._call,
            attempt_id=uuid.uuid4().hex,
            purpose="answer",
        )

    async def start(self, identity: AttemptIdentity, **_: object) -> None:
        return None

    async def observe(
        self, identity: AttemptIdentity, receipt: object, **_: object
    ) -> None:
        return None


def _estimate(request: ModelRequest, cap: int) -> int:
    text = len(request.system) + sum(len(m.content) for m in request.messages)
    return text // 4 + 1 + cap


class AliasModel:
    """The one `ModelPort` a batten host gives Tether. `request.model` is the agent's alias.

    Each call has a span, whose id goes to the provider as `traceparent`, and carries the
    attributes the host gives it.

    Order: the alias is bound to a Tether backend; the request carries a host actor; the
    ledger allows `model/alias/<alias>`; a `caller` alias has a live credential; the budget
    holds its estimate; the call is recorded as started. Any refusal happens before a request is sent and
    is audited without text."""

    provider = "batten"

    def __init__(
        self,
        binding: ModelBindingConfig,
        specs: Sequence[AliasSpec],
        capture: Capture,
        guard: Guard,
        attributes: Attributes | None = None,
        attributes_seconds: float = 2.0,
    ) -> None:
        """`specs` are the application's declared aliases: an alias not declared is unknown,
        and a request never asks for more output than the declared (approved) cap. `guard` is
        the ledger check, required: a host with no ledger passes explicit grants
        (`declared_grants`), never nothing. `attributes` describes a call for the
        audit log and gets at most `attributes_seconds`."""
        self._aliases, self._spend = binding.aliases, binding.spend
        self._capture, self._guard = capture, guard
        self._attributes, self._seconds = attributes, attributes_seconds
        self._caps = {s.id: s.max_output_tokens or DEFAULT_OUTPUT_TOKENS for s in specs}

    @property
    def spend(self) -> SpendStore:
        return self._spend

    def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        return self._stream(request)

    async def _stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        alias = request.model
        credential = host_credential_of(request)
        actor = credential.actor if credential is not None else HostActor("unknown")
        outcome, span = "ok", await self._span(request, credential, actor)
        ended: BaseException | None = None
        final: ModelResponse | None = None
        try:
            try:
                await span.open()
            except Exception:
                raise ModelAttemptDenied("audit_unavailable") from None
            binding, port = self._bound(alias)
            sent = await self._admit(request, binding, credential)
            held = await self._reserve(request, sent, binding)
            try:
                await span.capture("started")
            except Exception:
                await self._settle(alias, held, 0)
                raise ModelAttemptDenied("audit_unavailable") from None
            # Always: without a span of its own the call names none, never the one it was given.
            sent = sent.model_copy(update={"traceparent": span.traceparent})
            async with aclosing(self._answer(port, sent, alias, held)) as answer:
                async for item in answer:
                    if not isinstance(item, ModelResponse):
                        yield item
                        continue
                    final = item  # held until the ending is recorded
                    if item.usage is not None:
                        outcome = "ok" + _usage(item.usage).audited()
        except ModelAttemptDenied as error:
            outcome, ended = error.reason, error
            raise
        except BaseException as error:
            outcome, ended = "unavailable", error
            raise
        finally:
            await self._ending(span.finish(outcome), ended)
        if final is not None:
            yield final

    @staticmethod
    async def _ending(recording: Awaitable[None], ended: BaseException | None) -> None:
        """Record how the call ended, or refuse it, unless it has an ending of its own."""
        try:
            await recording
        except Exception:
            if not _stands(ended):
                raise ModelAttemptDenied("audit_unavailable") from None

    async def _span(
        self, request: ModelRequest, credential: HostCredential | None, actor: HostActor
    ) -> CallSpan:
        tags, call = request.tags, None
        if credential is not None:
            call = AgentCall(actor, tags.spec_id, tags.session_id, tags.turn_id)
        facts = await described(self._attributes, call, self._seconds)
        operation = f"model:stream:{request.model}"
        return CallSpan(self._capture, actor, operation, tags.model_call_id, facts)

    def _bound(self, alias: str) -> tuple[AliasBinding, ModelPort]:
        binding = self._aliases.get(alias)
        unbound = binding is None or not isinstance(binding.backend, TetherBackend)
        if unbound or alias not in self._caps:
            raise ModelAttemptDenied("unknown_alias")
        return binding, binding.backend.port

    async def _admit(
        self,
        request: ModelRequest,
        binding: AliasBinding,
        credential: HostCredential | None,
    ) -> ModelRequest:
        alias = request.model
        if credential is None:
            raise ModelAttemptDenied("permission_denied")
        if not await self._guard(f"model:stream:{alias}"):
            raise ModelAttemptDenied("permission_denied")
        update: dict[str, object] = {"model": binding.model}
        if binding.identity == "caller":
            if not await credential.authorization():
                raise ModelAttemptDenied("permission_denied")
            update["identity_mode"] = "caller"
        else:
            update |= {"identity_mode": "application", "credential": None}
        cap = min(request.max_output_tokens, self._caps[alias])
        update["max_output_tokens"] = cap
        return request.model_copy(update=update)

    async def _reserve(
        self, request: ModelRequest, sent: ModelRequest, binding: AliasBinding
    ) -> str:
        estimate = _estimate(request, sent.max_output_tokens)
        try:
            held = await self._spend.reserve(request.model, estimate, binding.budget)
        except Exception:
            raise ModelAttemptDenied("budget_unavailable") from None
        if held is None:
            raise ModelAttemptDenied("budget_exhausted")
        return held

    async def _answer(
        self, port: ModelPort, sent: ModelRequest, alias: str, held: str
    ) -> AsyncGenerator[StreamItem]:
        """Stream the provider's answer, with the text that waits joined (`read_ahead`), and
        settle what it cost. A call that failed before it answered costs nothing. One cut short
        after that, or whose usage the provider does not report, keeps its estimate, because the
        provider did work and did not say how much."""
        answered = False
        try:
            async with aclosing(read_ahead(port, sent)) as items:
                async for item in items:
                    answered = True
                    if isinstance(item, ModelResponse) and item.usage is not None:
                        estimate = _estimate(sent, sent.max_output_tokens)
                        used = _usage(item.usage).cost(estimate)
                        await self._settle(alias, held, used)
                    yield item
        except Exception:
            if not answered:
                await self._settle(alias, held, 0)
            raise

    async def _settle(self, alias: str, held: str, tokens: int) -> None:
        await settle_spend(self._spend, alias, held, tokens)


def host_credential_of(request: ModelRequest) -> HostCredential | None:
    """The host credential on a model request, checked against the session principal."""
    credential = request.credential
    if isinstance(credential, HostCredential):
        return (
            credential if credential.actor.subject == request.tags.principal else None
        )
    return None
