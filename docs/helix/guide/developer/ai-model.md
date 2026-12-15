# AI model

`batten.model` implements `batten.model/1`
([CONTRACT-024](../../02-design/contracts/CONTRACT-024-ai-model.md)): an application calls a
language model through a host-managed alias. It names an alias and sees the text, the token
usage and, optionally, a validated value. It never names a vendor, model, key or endpoint.

## Declare and call

```python
settings = {"model": {"aliases": [
    {"id": "summarize", "max_output_tokens": 300},
    {"id": "extract", "structured": True},
]}}

from batten.model import alias

done = await alias(context, "summarize").complete(
    [{"role": "user", "content": "Summarize this invoice: ..."}]
)
done.text, done.usage            # usage.input_tokens, usage.output_tokens; None when not reported

schema = {"type": "object", "required": ["total"], "properties": {"total": {"type": "number"}}}
found = await alias(context, "extract").complete(messages, schema=schema)
found.value                      # parsed JSON that validated against the schema
```

- Messages have a role of `system`, `user` or `assistant`, at most 64 messages and 100,000
  characters each. The output cap is the alias's `max_output_tokens` (default 1,024), which a
  call can lower with `max_tokens`.
- `schema` needs an alias declared `structured`. The model is asked for JSON only, and the
  reply must parse and validate (`invalid_output` otherwise; the tokens were still spent). The
  schema may use `type`, `properties`, `required`, `items`, `enum` and `additionalProperties`.
- Each alias has a token budget per window. Before a call, the input estimate (characters
  divided by four) plus the output cap must fit in what is left, else `budget_exhausted`
  and nothing is sent or charged. Actual tokens are charged after.
- The audit trail records `model:complete:<alias>`, the actor, the outcome and token counts
  (`ok in=30 out=12`), never prompt or output text.
- This capability writes nothing. A model-started write must go through an operation, with
  that operation's approval rules.

## Bind (host)

```python
from batten.capabilities import HostCapabilities, ModelBindingConfig
from batten.model import AliasBinding, Budget
from batten.model.https import AnthropicBackend, ChatCompletionsBackend

backend = AnthropicBackend(transport, key)      # key: async () -> str from batten.secrets
binding = ModelBindingConfig({
    "summarize": AliasBinding("<model id>", backend, Budget(tokens=2_000_000, window_seconds=86_400)),
    "extract": AliasBinding("<model id>", ChatCompletionsBackend(transport, host, key), Budget(500_000)),
})
HostCapabilities(gate, capture, settings, model=binding)
```

`transport` is the egress transport, so every call leaves on port 443 with no redirect.
Admission refuses a declared alias with no binding. `LocalApplication.models` carries the
binding in the local host. Any object with `async complete(request) -> Reply` is a backend.

## Limits

- The providers have been tested against fakes of the wire formats, not live services.
- Each call reserves an estimate (characters divided by four, plus the output cap) and settles
  what it used, so calls that run at once cannot pass the budget together. A call that fails
  before the provider answers costs nothing. One cut short after that keeps its
  estimate, and so does one whose usage the provider does not report.
- Spend is in memory and forgotten on restart, unless the host gives `ModelBindingConfig` another
  `spend`. On Databricks, list `model` in the stores binding's `components` and run
  `stores-migrate`: every instance then shares one budget in `model_spend`, kept across restarts.
  When that table cannot be reached, calls are refused before they are sent.
- An alias bound with `identity="caller"` is for agents only. `complete` refuses it
  (`permission_denied`), because it has no person's credential to send.
- Text completion only: no streaming, tool use or images.

## Agent aliases (Tether)

An agent (`batten.tether`, ADR-022) reaches its alias through the same binding. Wrap Tether's
own model adapter, and bind it like any backend:

```python
from batten.capabilities import ModelBindingConfig
from batten.model import AliasBinding, Budget, parse_aliases
from batten.tether import AliasModel, TetherBackend

specs = parse_aliases({"aliases": [{"id": "assistant", "max_output_tokens": 1024}]})
binding = ModelBindingConfig({
    "assistant": AliasBinding("<model id>", TetherBackend(port), Budget(500_000), identity="caller"),
})
model = AliasModel(binding, specs, observations, guard)   # the ModelPort the host gives Tether
```

- Each agent model call is checked against `model/alias/<alias>` (operation name
  `model:stream:<alias>`), refused before the request when the budget is exhausted, charged on
  the final usage and audited with token counts only.
- `specs` are the application's declared aliases: an undeclared alias is refused, and no request
  asks for more output than the declared cap. `guard` is the ledger's check and is required; a
  host with no ledger passes `declared_grants(agents, specs)`.
- `identity` is the host's choice: `application` (default) never forwards the person's
  credential; `caller` sends the signed-in person's and is refused without one.
- `complete` and structured output keep working for an `application` alias bound to a
  `TetherBackend`.
- On Databricks, `serving_alias` binds a model serving endpoint
  ([Run agents on Databricks](hosting.md#run-agents-on-databricks)). Its request tags name the
  person and the session to the workspace.

