# Notifications

Providers: [`batten.notify.smtp`](provider-notify-smtp.md), [`batten.notify.https`](provider-notify-https.md), [`batten.postgres.notify`](provider-postgres-notify.md). This page is the guide to using the capability; each provider page is the reference for its constructor, settings and limits.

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
  nothing; a key reused for another recipient or template is `invalid_request`. A send in flight
  under the same key is `backpressure`. Delivery is at-least-once: a crash after the provider
  accepted can send again once the claim lease ends.
- The operator sets ceilings per channel: `Limits(sends, window_seconds, per_recipient, daily)`
  and a `recipients` allowlist. A full window is `backpressure`.
- The audit trail records `notify:send:<channel>:<recipient>` and the outcome. It never
  records the address or the body.

## Bind (host)

```python
from batten.capabilities import HostCapabilities, NotifyBindingConfig
from batten.notify import ChannelBinding, Limits, Template
from batten.notify.memory import MemorySendLedger
from batten.notify.smtp import SmtpBackend

binding = NotifyBindingConfig(
    {"mail": ChannelBinding(SmtpBackend(host, 587, "noreply@example.test", user, password),
                            {"invoice-paid": Template("Invoice $number", "Hi $name, paid.")},
                            Limits(sends=100, window_seconds=60, per_recipient=5, daily=2000),
                            recipients=frozenset({"sam"}))},   # omit to allow every addressable identity
    directory,                      # async address(recipient, kind) -> str | None
    MemorySendLedger(),             # any SendLedger: claim, commit, release
)
HostCapabilities(gate, capture, settings, notify=binding)
```

Admission refuses a declared channel or template without a binding
(`capability_unavailable`). `LocalApplication.notify` carries the binding in the local host.
`batten.notify.memory` has an `Outbox`, `MemoryDirectory` and `MemorySendLedger`. Any object with
`async deliver(message) -> str` is a backend.

`batten.notify.https.HttpsBackend` posts a JSON skeleton you write to one host (port 443) through
the egress `Transport`. Each string leaf may use `$to`, `$subject`, `$body` and `$sender`; values
fill one leaf at a time, so they cannot add keys. The credential comes from an async `key()` you
back with `batten.secrets`. Set `format` to `html` or `chat` when the service renders markup, so a value cannot inject a link or a mention. Set `success_json` for an API that answers 200 with an error body, or
a refusal will be recorded as accepted. `SmtpBackend` takes `tls="starttls"` or `"implicit"` and
a `context` for what to trust.

On Databricks the same channel settings go in the `notify` setting of the stores binding in the host document (list `notify` in its `components`); the host builds the ledger, reads credentials from the `secrets` binding and sends through the `egress` transport, and addresses people from the roster. A credential is read only for a send the channel's permission allows; one that cannot be read fails that send as `unavailable`, not the host's start.

A local profile can carry the same settings in a `notify` section (`channels` and a `directory`
of identity to `{email, chat}`); a credential names a purpose from `secrets.purposes`.

To stop a channel, deny or revoke `notify/channel/<id>`, or take its credential out of the source.

## Limits

- SMTP and the generic HTTPS backend ship. SMTP is tested against a local sink and the HTTPS backend against a fake transport; neither has run against a real relay or provider.
- The local send ledger is in memory: keys and windows are forgotten on restart, and two instances do not share them. The Databricks host admits notification channels only over the PostgreSQL ledger (`batten.postgres.notify`, built from the stores binding's `notify` setting), which keeps accepted keys for 30 days and shares keys and ceilings across instances. Its windows are fixed buckets, so a ceiling may admit up to twice its count across a bucket boundary. Neither has run on a workspace, and whether an app can reach a mail or chat host through the workspace egress policy is unmeasured.
- Recipients are single identities; there are no groups.
- Delivery is accepted or refused only; there is no delivery tracking.
