# Notifications

`batten.notify` implements `batten.notify/1`
([CONTRACT-022](../../02-design/contracts/CONTRACT-022-notifications.md)): one-way messages
to a person through a channel the host provides. The application never sees an address, a
credential or a backend.

## Declare

```python
settings = {"channels": [{"id": "mail", "kind": "email", "templates": ["invoice-paid"]}]}
```

`kind` is `email` or `chat`; ids and template names are lower-case slugs.

## Send

```python
from batten.notify import channel

receipt = await channel(context, "mail").send(
    "sam", "invoice-paid", {"number": 7, "name": "Sam"}, key="invoice-7-paid"
)
```

- The recipient is an identity the host's directory can address for that channel kind;
  otherwise `recipient_refused`.
- Values are strings, numbers or booleans (at most 32, 1,024 characters each). Text comes
  from the operator's template, filled from `$name` placeholders; a missing value, or a
  line break in a subject, is `invalid_request`. The application supplies no header.
- `key` makes the send idempotent per channel: a repeat returns the first receipt and sends
  nothing. A channel accepts at most `Limits.sends` messages per window, else `backpressure`.
- The audit trail records `notify:send:<channel>:<recipient>` and the outcome. It never
  records the address or the body.

## Bind (host)

```python
from batten.capabilities import HostCapabilities, NotifyBindingConfig
from batten.notify import ChannelBinding, Ledger, Limits, Template
from batten.notify.smtp import SmtpBackend

binding = NotifyBindingConfig(
    {"mail": ChannelBinding(SmtpBackend(host, 587, "noreply@example.test", user, password),
                            {"invoice-paid": Template("Invoice $number", "Hi $name, paid.")})},
    directory,                      # async address(recipient, kind) -> str | None
    Ledger(Limits(sends=100, window_seconds=60)),
)
HostCapabilities(gate, capture, settings, notify=binding)
```

Admission refuses a declared channel or template without a binding
(`capability_unavailable`). `LocalApplication.notify` carries the binding in the local host.
`batten.notify.memory` has an `Outbox` and `MemoryDirectory` for tests. Any object with
`async deliver(message) -> str` is a backend, which is how a chat service is bound.

## Limits

- Only an SMTP email backend ships; it uses STARTTLS and has not run against a relay.
- Idempotency keys and rate windows are in memory and forgotten on restart.
- Recipients are single identities; there are no groups.
- Delivery is accepted or refused only; there is no delivery tracking.
