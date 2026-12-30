<!-- provider: batten.model.https -->
<!-- store: A language model provider's HTTPS API, through the egress transport -->
<!-- evidence: Tested against fakes of the wire formats; no live service -->
<!-- helix:publish audience=developer page=provider-model-https kind=reference voice=onboarding budget=300 -->
<!-- helix:source packages/batten/src/batten/model/https.py sha256:1064572c59f3fc49 -->
<!-- helix:source docs/helix/guide/developer/ai-model.md sha256:6fec8b4520cc7121 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-024-ai-model.md sha256:273ad3e1902451cb -->

# batten.model.https

`AnthropicBackend` and `ChatCompletionsBackend` call a language model for `batten.model/1`. An application names an alias and sees the text, token usage and optionally a validated value. It never names a vendor, model, key or endpoint.

## Configuration

| Backend | Arguments |
|---|---|
| `AnthropicBackend` | `transport`, `key`, `host='api.anthropic.com'`, `timeout_ms=60000` |
| `ChatCompletionsBackend` | `transport`, `host`, `key`, `path='/serving-endpoints/chat/completions'`, `timeout_ms=60000` |

`key` is an async function returning the provider key. Back it with `batten.secrets`. `transport` is the egress transport, so every call leaves on port 443 with no redirect.

The operator binds each alias with `AliasBinding(model_id, backend, Budget(tokens, window_seconds))`. Admission refuses a declared alias with no binding. `LocalApplication.models` carries the binding in the local host. On Databricks, `serving_alias` binds a model serving endpoint.

## Minimal example

```python
from batten.capabilities import HostCapabilities, ModelBindingConfig
from batten.model import AliasBinding, Budget
from batten.model.https import AnthropicBackend

binding = ModelBindingConfig({
    "summarize": AliasBinding("<model id>", AnthropicBackend(transport, key),
                              Budget(tokens=2_000_000, window_seconds=86_400)),
})
HostCapabilities(gate, capture, settings, model=binding)
```

The application then calls `alias(context, "summarize").complete([{"role": "user", "content": "..."}])`.

## Local testing

Any object with `async complete(request) -> Reply` is a backend, so tests bind a fake. The shipped tests run the backends against fakes of the wire formats in `tests/model`. Do not point a test at a live service.

## Known limits

- Text completion only: no embeddings, streaming, tool use or images.
- Each call reserves an estimate (characters divided by four plus the output cap) and settles what it used. A call that fails before the provider answers costs nothing.
- Spend is in memory and forgotten on restart. On Databricks, list `model` in the stores binding's `components` and every instance shares one budget in `model_spend`, through `batten.postgres.model.PostgresSpend`. When that table cannot be reached, calls are refused before they are sent.
- An alias bound with `identity="caller"` is for agents only. `complete` refuses it.
- Structured output is checked against a small JSON Schema subset: `type`, `properties`, `required`, `items`, `enum` and `additionalProperties`.
