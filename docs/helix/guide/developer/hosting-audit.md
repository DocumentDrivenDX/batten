<!-- helix:publish audience=developer page=hosting-audit kind=explanation voice=onboarding budget=1550 reviewed=2026-12-30/evaluator-hosting-1/f58f04fb2a6a844f -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:feca230e4c1703db -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:ee1218586757a09d -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->
<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->

# Carry attribution and keep the audit record
The host preserves the initiating user, authorized delegation and actual executor through background jobs and remote workers. Local fixtures exercise these boundaries without proving deployed identity.

OpenTelemetry covers system calls, while durable audit records decisions and uncertain effects independently of trace sampling. Missing required attribution or audit capabilities block execution.

## Keep the audit record on Databricks

A Databricks App loses its disk when it restarts, so `audit.jsonl` does not last there. List
`audit` in the stores binding's `components` and run `stores-migrate`. The host then commits
each audit frame to `audit_events` in the stores schema before it goes on:

```sql
SELECT at, actor, operation, status, frame
FROM batten_store.audit_events WHERE application = '<application id>' ORDER BY seq;
```

A call whose first frame cannot be written is refused and nothing runs. A change whose last
frame cannot be written is `uncertain`: look at the target before you repeat it. Each
operation adds at least two rows and each capability call two more. The host can add rows and
read them, not change or remove them.

How long to keep them is set by the client's record rules, at
least the longest engagement review: keep everything until then.

Only the operator removes rows,
with the command below. The table is not filled on a host whose binding does not list `audit`, and the approval app does not
use it.

## Remove old audit rows

```sh
python -P -m batten.hosting.databricks audit-retention BUNDLE DEPLOYMENT \
  --as user:ana@example.com --older-than-days 2600
```

The command checks the `databricks-operator` lock and the installation marker like the other operator
commands, and connects as the provisioning login (`BATTEN_PROVISION_DATABASE_URL` or
`BATTEN_PROVISION_USER`). It deletes the rows of this deployment's application that are older than the
number of days you name.

The row it leaves behind is written in the same transaction. It is an `audit_events` row with
`operation` `audit-retention`, `status` `removed` and `actor` the person named by `--as`. Its `frame`
holds the application, the database login, the period, the cutoff and the number of rows removed.
Its `at` is the time of the deletion.

The row is written even when nothing was old enough. A later run removes it only once it is older than that run's period.

Rows of other applications are not touched. The append-only guard
is lifted for the deletion and back on before the transaction ends. No app, route or capability can
reach the command: it is not in the host's process, and the runtime login lacks the privilege.

## Export the audit record

Every host writes `audit.jsonl` and `spans.jsonl` in its audit directory. To send a copy to
an OpenTelemetry collector, the operator sets these environment variables before start:

| Variable | Value |
|---|---|
| `BATTEN_OTLP_ENDPOINT` | Base URL of the collector. HTTPS, or HTTP on loopback. For HTTP the host appends `/v1/logs` and `/v1/traces`; for gRPC the URL has no path |
| `BATTEN_OTLP_PROTOCOL` | `http/json` (the default), or `grpc`, which needs the `otlp-grpc` extra of `novirhyza-batten-local` |
| `BATTEN_OTLP_HEADERS` | Optional `name=value` pairs, comma separated, values percent-encoded |

The copy holds people's subject ids, so treat the collector as an audit store. An
application cannot turn the export on or off. If the collector fails, calls continue and
`audit.jsonl` gains a frame with `"type": "export"` that states the failure and the number of
frames lost.

**Operator-trusted destinations.** The operator alone sets the addresses below: no application
and no end user can name or change one. These connections do not pass through the
resolved-address rule that capability egress applies; the always-on address policy of
`batten.hosting.databricks._egress` covers application egress only. A deployer must therefore
point them only at destinations they trust, because nothing on these paths refuses an address
that resolves to a private, loopback or link-local range.

- **The OTLP collector** (`BATTEN_OTLP_ENDPOINT`). The headers are sent only over HTTPS with a
  verified certificate, or over HTTP to a collector on loopback.
- **The Files API host** that Databricks Volumes reach. The token is sent only over HTTPS with a
  verified certificate, or over HTTP on loopback when the operator's code allows it.
- **The model serving workspace** (`workspace` of `serving_alias`). The token is sent only over
  HTTPS with a verified certificate. A workspace reached over a private link resolves to a
  private address.
- **The email relay** (`host` of an `smtp` notification channel). The user name and password are
  sent only after STARTTLS or implicit TLS with a verified certificate. An internal relay on a
  private address is the common case.

If anyone but the operator can ever set one of these addresses, through a declaration, a request
or a stored record, the address checks of application egress apply.

A Databricks App can send the copy to Unity Catalog. Turn on the App's telemetry export and choose
its tables; Databricks then runs a collector inside the App that speaks gRPC only.

Set
`BATTEN_OTLP_PROTOCOL=grpc` and `BATTEN_OTLP_ENDPOINT` to the address the App finds in
`OTEL_EXPORTER_OTLP_ENDPOINT`, `http://localhost:4314` when this ran on 2026-12-15. Audit frames
arrive in the logs table and spans in the spans table, with the same trace ids. Databricks puts
the App's own output in the logs table too.

An operation can name input fields to keep with its audit frames, refusals included:

```python
Operation("read_document", False, attributes=(("workspace", "workspace_id"),))
```

Name ids and codes only. A value that is not a short scalar is left out and its name is
listed in `omitted`.

In a packaged release, put the same slots in `capabilities.json`. Every host that serves the
release uses them:

```json
{"audit": {"save": {"engagement": "engagement_id"}}}
```

An agent's frames (turns, model and tool calls, approvals, state changes and refusals) have no
input fields to name. Give the host a function that looks up what the session belongs to:

```python
async def attributes(call: AgentCall) -> dict[str, object]:
    return {"workflow": call.agent, "engagement": await engagement_of(call.session)}

AgentOperator(agent_binding, facts=FACTS, attributes=attributes)
```

`AgentCall` comes from `batten.tether` and names the `actor`, `agent`, `session`, `turn` and, for
a tool call or its refusal, the `operation`. `agent` and `turn` are None for a check made outside a
turn. The function is asked for each frame, tens of times in a turn, so keep what it looks up in
memory. One that fails or takes longer than `fact_timeout_seconds` does not stop the call or
lose the frame, which then lists `attributes` in `omitted`.

Both this function and `authorize` can read a record with `await call.query("get", {"id": ...})`.
It runs one of your operations that do not change data, as the session's person, inside the
function's time limit, and it is recorded like any call. A query that does not succeed leaves
`attributes` omitted and makes `authorize` a denial. The queries of
`attributes` run one at a time, and waiting counts in the limit, so keep what they return in memory.

A person who follows a session, as a chat page does, has one audit row for each event they are
given and one as the stream opens. Plan for this before you go live:

- **Each event waits for one audit write.** On local PostgreSQL 18 that took about 1 ms, and 95 of
  100 took less than 2 ms. A database across a network takes longer. An `attributes` function is
  asked for each of these rows, and the event waits for it too.
- **No row, no event.** If the row cannot be written, the stream ends with a `stream_failed` event,
  reason `audit_unavailable`. The turn goes on. A browser's `EventSource` then connects again by
  itself; close it on `stream_failed` if you want to tell the person instead.
- **A streamed piece of text is three events**, so it makes three rows, and a fourth for the turn's
  own check. Text that arrives while a check runs is joined into one piece of up to 1,000
  characters, so a slower database gives fewer and larger pieces. The first piece never waits. A
  single piece of more than 1,000 characters from the provider passes as it is.
- **Text that waits is dropped when the model call is closed**, up to 64 pieces and one being read. A
  follower never sees it. If the turn was cancelled or the model's time ran out, they get a
  `reply_reset` event (`cancelled` or `outage`): discard the text of that reply. If a check refused,
  the text stops and the turn ends, with no `reply_reset`.
- **What the record does not show:** each separate check of one event (two to four are made).
  Checks for an event that was never sent are not shown, and neither are the checks of a heartbeat every 15 seconds. A refused check
  is always recorded.

A client that sends a W3C `traceparent` header joins its own trace to these records. The
header is never used as identity. Requests to your declared connections and to model providers
carry a `traceparent` of their own, so a service that records it can be matched to the call.
