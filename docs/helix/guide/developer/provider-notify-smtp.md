<!-- provider: batten.notify.smtp -->
<!-- store: An SMTP relay, over STARTTLS or implicit TLS -->
<!-- evidence: Tested against a local sink; no real relay -->
<!-- helix:publish audience=developer page=provider-notify-smtp kind=reference voice=onboarding budget=250 reviewed=2026-12-30/evaluator-providers-2/36ab1a6ada9460a6 -->
<!-- helix:source packages/batten/src/batten/notify/smtp.py sha256:04e42311971688b0 -->
<!-- helix:source docs/helix/guide/developer/notifications.md sha256:41e7a7eefd5c1642 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-022-notifications.md sha256:484b150833cde087 -->

# batten.notify.smtp

`SmtpBackend` delivers one-way email through a channel of `batten.notify/1`. The application never sees an address, a
credential or the backend.

## Configuration

`SmtpBackend(host, port, sender, username=None, password=None, timeout=10.0, tls='starttls', context=None, credentials=None)`

| Argument | Meaning |
|---|---|
| `tls` | `starttls` (default) or `implicit` |
| `context` | An `ssl.SSLContext` that says what to trust |
| `credentials` | An async callable returning `(username, password)` or `None`, for a credential read from `batten.secrets` |
| `timeout` | Seconds, default 10 |

The operator binds a channel with `ChannelBinding(backend, templates, limits, recipients=...)` inside a
`NotifyBindingConfig(channels, directory, ledger)`. `directory` is an async `address(recipient, kind)` that returns an address or
`None`. A local profile can carry the same settings in a `notify` section.

## Minimal example

```python
from batten.capabilities import HostCapabilities, NotifyBindingConfig
from batten.notify import ChannelBinding, Limits, Template
from batten.notify.memory import MemorySendLedger
from batten.notify.smtp import SmtpBackend

binding = NotifyBindingConfig(
    {"mail": ChannelBinding(SmtpBackend(host, 587, "noreply@example.test", user, password),
                            {"invoice-paid": Template("Invoice $number", "Hi $name, paid.")},
                            Limits(sends=100, window_seconds=60, per_recipient=5, daily=2000),
                            recipients=frozenset({"sam"}))},
    directory,
    MemorySendLedger(),
)
HostCapabilities(gate, capture, settings, notify=binding)
```

## Local testing

`batten.notify.memory` has an `Outbox`, `MemoryDirectory` and `MemorySendLedger`, so tests need no network. The SMTP backend
itself is tested against a local sink in `tests/notify`.

## Known limits

- Never run against a real relay or mail provider.
- The local send ledger is in memory: idempotency keys and windows are forgotten on restart, and two instances do not share them.
- Delivery is at-least-once, and the result is accepted or refused only; there is no delivery tracking.
- Recipients are single identities; there are no groups.
- A subject containing a line break is refused as `invalid_request`.
