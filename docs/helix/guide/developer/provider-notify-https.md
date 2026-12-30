<!-- provider: batten.notify.https -->
<!-- store: One HTTPS JSON endpoint on port 443 -->
<!-- evidence: Tested against a fake transport; no real provider -->
<!-- helix:publish audience=developer page=provider-notify-https kind=reference voice=onboarding budget=350 reviewed=2026-12-30/evaluator-providers-2/ce966856eba5cf5e -->
<!-- helix:source packages/batten/src/batten/notify/https.py sha256:288a2819e74382da -->
<!-- helix:source docs/helix/guide/developer/notifications.md sha256:41e7a7eefd5c1642 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-022-notifications.md sha256:484b150833cde087 -->

# batten.notify.https

`HttpsBackend` posts a JSON skeleton you write to one host through the egress `Transport`. It serves `batten.notify/1`
for services that take an HTTP request, such as a chat webhook or a mail API.

## Configuration

`HttpsBackend(transport, key, config)` where `key` is an async function returning the credential as a string (back it with `batten.secrets`). It may be `None` only when `credential_header` is `None`. `HttpsBackendConfig` fields:

| Field | Default | Meaning |
|---|---|---|
| `host` | required | The one host, on port 443 |
| `target` | required | The request path |
| `request` | required | The JSON skeleton. Each string leaf may use `$to`, `$subject`, `$body` and `$sender` |
| `sender` | required | The sender value |
| `credential_header` | `Authorization` | Header that carries the credential |
| `credential_scheme` | `Bearer` | Scheme prefix |
| `idempotency_header` | none | Header that carries the send key |
| `success_json` | none | A path and value that must match, for APIs that answer 200 with an error body |
| `id_path` | none | Where the provider's message id is in the answer |
| `refused_statuses` | empty | Status codes recorded as refused |
| `timeout_ms` | 10000 | Request time limit |
| `format` | `plain` | `plain`, `html` or `chat`; set it when the service renders markup so a value cannot inject a link or mention |

Values fill one leaf at a time, so they cannot add keys.

## Minimal example

```python
from batten.notify.https import HttpsBackend, HttpsBackendConfig

backend = HttpsBackend(
    transport, key,
    HttpsBackendConfig(host="hooks.example.test", target="/send",
                       request={"to": "$to", "text": "$body"}, sender="desk",
                       format="chat"),
)
```

Bind it in a `ChannelBinding` as in [batten.notify.smtp](provider-notify-smtp.md).

## Local testing

Use a fake `Transport`, as `tests/notify` does, and `batten.notify.memory` for the ledger and directory. Do not point it at a real service
in tests.

## Known limits

- Without `success_json`, an API that answers 200 with an error body is recorded as accepted.
- Never run against a real provider. No vendor adapter or OAuth-flow backend ships.
- Whether an app can reach a mail or chat host through the workspace egress policy is unmeasured.
- Delivery is at-least-once and has no tracking beyond accepted or refused.
