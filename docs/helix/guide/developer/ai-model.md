# AI model

Providers: [HTTPS model backends](provider-model-https.md). This page is the guide to using the capability; the provider page is the reference for binding it.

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

The operator binds each alias with `AliasBinding` and a `Budget`, and hands the result to `HostCapabilities` as `model=`.
Admission refuses a declared alias with no binding. The backends, their arguments and a runnable binding
are on [the HTTPS model provider page](provider-model-https.md), which is the reference for them.

## Limits

- An alias bound with `identity="caller"` is for agents only. `complete` refuses it
  (`permission_denied`), because it has no person's credential to send.
- Text completion only: no streaming, tool use or images.
- How spend is reserved, kept across restarts and shared on Databricks is a provider matter:
  see [the provider page](provider-model-https.md#known-limits).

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
  ([Run agents on Databricks](hosting-databricks.md#run-agents-on-databricks)). Its request tags name the
  person and the session to the workspace.

