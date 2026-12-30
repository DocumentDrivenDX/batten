<!-- helix:publish audience=developer page=hosting kind=explanation voice=onboarding budget=800 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:0c5b93fde38d1554 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:a1d1a2c2619dc3f9 -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:496f18dd0d526258 -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->

<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-010-platform-assets.md sha256:37a6ebc7946ae5b4 -->

# Choose a host

A host profile binds the application to identity, resources, providers and lifecycle ownership. Changing that profile preserves the application's declared business meaning.

## Develop locally

The required local pattern uses stubbed authentication with explicit fabricated actors and loopback-only access. Those actors pass through normal authorization checks; a missing actor is refused.

Truss and UMF table access share one PostgreSQL 18 pgserver instance. The composition root owns or borrows that instance once; each module borrows its binding. Shared hosting preserves table ownership and permission boundaries. Closing one borrower leaves the others usable.

Starting or reloading an application preserves records. Migration and reset are explicit operations. Local Tether execution uses a host-configured model API; see [platform integrations](integrations.md).

Fabricated identity is restricted to local hosting. A local configuration is not evidence of deployed identity or service behavior.

For a compiler-free local PostgreSQL install, use `batten tables-install BUNDLE`
with the pinned `umf-migration-runtime` wheel (attached to the UMF GitHub release; it
applies only `umf.prepared-table-migrations/2` plans, so prepare a `/1` plan again). Supply `--data DIRECTORY`,
`--prepared-migration FILE --artifact-sha256 A --binding FILE --binding-sha256 B
--approve-digest D`, and `--config FILE --config-sha256 C`. The config contains
`configuration`, `people`, and `memberships`. The command checks the bundle's
exact source and writes a fresh database and installation reference. The
configured generated host can then use that reference when binding the table
runtime.

### Who may call an action

Operations are denied by default on every host that serves a prepared release: `batten run`,
the Databricks host and its jobs. Each action in the release's `umf.actions` must declare an
`authorization`:

| Declared | What the host does |
|---|---|
| `roles` | Only a caller holding one of the roles passes: a person, a local fixture actor, or the job's service principal. Anyone else is refused before a hook runs |
| `policy` | The call reaches the worker, which decides |
| nothing | Every call is refused, and the worker never sees it |

The caller sees `denied`. To find the cause, read the host's log or the output of
`prepare_databricks_app.py`: each names every action that will be refused. The fix belongs to
the application: declare the authorization, export a new release, and have the operator prepare
it again and update the pinned digest. An operator cannot add a grant to a deployment.

### Re-admit a local bundle

Stop the local host and run `batten run BUNDLE --data STORE --readmit` with
the reviewed `--prepared-sha256`, `--postgres-install` and
`--postgres-install-sha256`. You can add nullable fields to existing tables.
A new required field needs a literal default. Readmission refuses new tables,
changes to existing fields and rules, and computed defaults. Batten prints the
generated DDL before applying it. It reserves 64 KiB of the worker's 4 MiB
message budget for operation inputs.

If readmission is killed, its disposable PostgreSQL cluster can remain in
a `batten-readmit-*` directory under your system's temporary directory.
After confirming the directory belongs to the stopped readmission, use
pgserver's PostgreSQL 18 `pg_ctl -D DIRECTORY/pgdata -m fast -w stop`
if the scratch server is still running, then remove that temporary directory.
Use the scratch path here. Your application data is in the separate `--data`
directory.

### Run an app with an engine of your own

An application's logic can be a Python object in the host's process instead of a worker. You install it;
the bundle carries `prepared.json` (`umf.app.local-postgres/2`) and no `worker.mjs`:

```python
from batten.hosting.local.engine import main
from batten.umf_postgres.local.app_engine import AppAnswer, AppCall


class Engine:
    def __init__(self, definition):
        self.definition = definition

    def answer(self, call: AppCall) -> AppAnswer:
        if call.operation == "snapshot":
            return AppAnswer({"ok": True, "records": call.records})
        change = {"kind": "update", "record": "week", "key": "w1", "values": {"state": "sent"}}
        return AppAnswer({"ok": True}, [change])


main(Engine)
```

Run that program with the arguments of `batten run`, `--init` and `--readmit` included. Batten checks the
person and their roles, reads the rows, applies every change of the answer or none, and records the
receipt, in one transaction. Refuse a call with `AppAnswer({"ok": False, "code": "WEEK_CLOSED"})`.

The engine runs with the host's authority. An answer that takes over 10 seconds is not applied: its
transaction is ended, waiting writes go through, and the log says `the app engine has not answered ACTION`.
If the action never answers, its caller waits and it keeps one of the host's four concurrent calls. After
such a line, restart the host. It waits for the hung call when asked to stop, so kill it. Committed changes and receipts are kept. Then fix that action, or it
will hang again.

Local host only. Proposed in
[SD-050](../../02-design/solution-designs/SD-050-an-app-engine-in-the-hosts-process.md).

### Take larger requests in a bundled app

A bundled app takes operation request bodies up to 16 KiB. To take more, start it with
`batten run BUNDLE --max-request-bytes BYTES`, up to 1048576. The release cannot raise
the bound itself. Hooks get a message bound to match (four times the request bound, at
least 1 MiB). The worker still takes at most 64 KiB of operation and inputs, because the
rest of its message is the snapshot; a larger call is refused as `invalid`
(`inputs_too_large`) unless a hook proceeds with smaller inputs. Send a large structure
as one JSON string. See CONTRACT-015.

The hooks of a bundled app are TypeScript modules run in a Node process, on the local host
only. They and the prepared worker are transitional:
[SD-037](../../02-design/solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md)
rules that no Node process runs on a host and withdraws them. Write new hooks in Python,
as operator-installed code that the deployment names. Do not build on bundled `.mjs` hooks.

### Keep agent sessions

Name a schema in `LocalApplication(agent_schema="batten_agent")` and install the `tether` extra of
`novirhyza-batten-local`. The sessions of your agents are then kept in the local PostgreSQL and
survive a restart. Without it they live in memory.

```python
await local.initialize()                     # once: the tables and the agent schema
await local.open()
store = local.agent_store
runtime = await AgentRuntime.open(..., binding=replace(binding, storage=store.storage))
api = mount_api(runtime, authenticator, origin=origin, store=store)
local.mount(api, drain=runtime.aclose)
```

- **Creating the schema.** `LocalRuntime.initialize` creates it with the other tables. For a data
  directory you already have, or after an upgrade of Tether, stop the host and call
  `await local.provision_agent_store()`. Running it again changes nothing. `open` never creates or
  migrates the schema: it refuses one that is missing or out of date. On Databricks no application
  code creates it: an operator runs `--provision` or `stores-migrate` with an identity of their own.
- **After a crash.** `store=` gives the local host the recovery of the Databricks host. A turn
  whose process was killed becomes `interrupted` within about 30 seconds of its lease ending (a
  lease lasts 30 seconds), the next time the person uses the app, and can be resumed.
- **When you revoke a person.** `local.identities.revoke(subject)` ends the session streams they
  have open in a page: at the next event, which they do not get, or at the next heartbeat (15
  seconds). This needs an authenticator that asks the host each time, as
  `HostAuthenticator(lambda request: local.identities.resolve(request.cookies.get("batten_local")))`
  does. It also stops a turn of theirs that is running, and a stream your own code reads with
  `runtime.client(actor).follow`, the next time the agent policy is asked: before each model and tool
  call and before streamed text is handed over. Text that was not handed over by then is never shown.
  Signing out does the same for what was started from that session. The audit record says
  `person_not_admitted`.

### Move files

Give one `Transfers` value to your hook and to the host: `LocalApplication.transfers`, or
`DatabricksBindings.transfers` on Databricks. The hook decides who
may move which object and returns a token; the host moves the bytes to or from the storage
resource you declared.

```python
from batten.asgi import Transfers

transfers = Transfers()


async def attach(call, context, proceed):
    token = await transfers.upload(
        call,
        resource="attachments",
        key=uuid4().hex,
        size_bytes=call.inputs["size"],
        media_type="application/pdf",
    )
    return OperationOutcome("succeeded", "", {"token": token})
```

The page sends the file with `fetch`: `PUT` to `api/transfers`, with the token in
`x-batten-transfer` and the same media type and size. For a download, the hook calls
`transfers.download` with a `filename`, and the page sends `POST` to the same address. A link
cannot carry the header, so read the response as a blob and save it.

A token works once, for that person's session, for 60 seconds. If an attempt fails, invoke the
operation again for a new one. An upload never replaces an object, so choose a fresh key, and
record the attachment in a second operation that finds the object with `stat`. `upload` and
`download` raise `ValueError` for an unusable value, `RuntimeError` when too many tokens are
pending and `StorageError` when the token store cannot answer.

The store's `max_chunk_bytes` must be at least 64 KiB for uploads.

**When the store cannot refuse to replace.** Unity Catalog Volumes cannot, so an `upload` token is
refused there when it is used. Let the host name the object instead:

```python
token, object_id = await transfers.upload_assigned(
    call, resource="attachments", size_bytes=call.inputs["size"], media_type="application/pdf",
)
```

Return the token and record the id. The id is not a storage key: pass it to
`transfers.download_assigned(call, object_id=...)`, or in a hook to
`context.assigned("attachments")`, which has `open_read`, `stat` and `delete` and cannot write. The
object is in a namespace, `.batten-assigned`, that only the host's upload route writes. `upload`,
`download` and `context.storage` refuse a key there, and a listing leaves it out.

Where the store can enforce create-only, the host still uses it, so declare the `create_only`
feature. On Volumes the write has no condition. There, that nothing is replaced rests on the
host-assigned name and the closed namespace, not on the store. A person or program that writes to
the volume outside Batten is not bound by it. This is tested with a fake Files API only. The
Files API host that carries real Volumes traffic is an operator-configured destination that is
not address-checked; see *Export the audit record* below.

**On Databricks**, the standalone host serves `/api/transfers` and the embedded host serves
`transfers` under the path where you mount `batten.api`, both behind the request gate. List
`transfers` in the stores binding's `components` and run `stores-migrate`. Pending tokens are then
rows in the stores schema, so any instance can serve a token that another issued, and only one
does. The release must declare the storage resource; with the `person` authority its bytes move
under the signed-in person's own token. A token belongs to the person, not to one browser session,
because the Apps proxy forwards no session. This is tested on local PostgreSQL and has not run on
a workspace.

### Give one operation more time

Set `timeout_seconds` on the `Operation`, and raise the operator's ceiling with
`LocalSettings.max_operation_seconds`. Without that ceiling an operation can only ask for less than
the host's default. A job has a ceiling of its own ([jobs](jobs.md#how-long-a-run-may-take)). A transfer runs under the limit of the operation that issued its token.

## Run a standalone service

In the standalone pattern, Batten owns its service lifecycle inside operator-managed infrastructure. The operator supplies authenticated identity, approved providers and resources.

Batten does not provision that infrastructure. A platform choice such as Lakebase is separate from the hosting pattern.

## Embed in an existing host

An embedding application supplies services through Batten's public API. It can lend a database service and retain ownership of its lifetime.

### On Databricks

An application can be the root of a Databricks App and keep its own pages and routes:

Start it through Batten's Apps launcher, which names the platform and then runs your script or
module as `__main__`: `command: [python, -P, -m, batten.hosting.databricks.apps, app.py]`.
`EmbeddedHost.from_environment` refuses to start when no launcher named the platform. An
application with an entry module of its own calls `batten.hosting.databricks.apps.run(main)`.
The deployment's `platform` (`apps`, written by the preparation) must agree with the launcher.

```python
from batten.hosting.databricks.embedded import EmbeddedHost

batten = EmbeddedHost.from_environment(Path("app.bab"), Path("deployment"))

@asynccontextmanager
async def lifespan(app):
    async with batten.open():
        yield

app = Starlette(lifespan=lifespan, routes=[Route("/", home), Mount("/api", app=batten.api)])
app.add_middleware(batten.gate)  # last, so that it runs first
batten.serve(app)
```

- **Every route needs a signed-in person**, yours included. A handler reads them from
  `request.state.actor`. The host does not open when the gate is not installed, and WebSockets are
  refused.
- **`OPTIONS` never reaches your code.** The Databricks Apps proxy passes an anonymous `OPTIONS`
  request to the App on any path, and returns what the App answers. The host answers every
  `OPTIONS` itself, before the gate, with an empty `204`. `batten.serve(app)` installs that layer
  in front of the whole application. If you run the server yourself, give it `batten.front(app)`
  and not `app`: the host does not open when its lifespan did not pass through the front layer.
  Answers are counted in one audit row a minute (`ingress:options`, with `answered`), never one
  row per request. The default is no cross-origin policy. The operator may let a
  browser on another origin read: set `BATTEN_CORS_ORIGINS` (in the App's `app.yaml` environment) to a comma-separated list of exact `https` origins, for example
  `https://reader.example.org`; a wildcard, `http`, `null` or a path stops the host at start. The
  host then answers that origin's preflight for `GET` or `HEAD` itself, still without calling your
  code. It never allows cookies or other credentials, so the call arrives without a signed-in
  person. It has not been run on a workspace.
- **Your own routes** call an operation with
  `await batten.invoke(request, "submit", {...}, key=<a UUID>)`. An action that changes data needs the
  key; the same key again returns the first result. They use a declared capability with `async with batten.capabilities(request) as context:`. Both act as
  the person who sent the request and are recorded. A capability context lasts at most the host's
  time limit, 30 seconds by default.
- **`batten.api`** serves `session`, `credentials`, `readiness`, `operations/<operation>` and, when the release
  declares them, `realtime/<channel>` and the agent API at `agent/...`, under the path you mount it
  at. It serves `transfers` when the operator binds it ([move files](#move-files)).
- **Health.** `/healthz` answers without a person and says only `ok`. Only something inside the
  App can ask it: the Databricks Apps proxy answers that path itself, 200 with no body, whatever
  state the host is in. From outside, use `readiness`. It tells a signed-in person whether the
  host can record the next call, and answers 503 when it cannot. With UMF tables it also answers 503,
  with `tables` set to `changed`, when the installed tables are no longer the ones the host started
  with, as after an [upgrade](#upgrade-umf-tables): restart the App then.
  `/readyz` answers a probe without a person: 200 or 503 with `{"ready": true|false}` and nothing
  else. Ready means open, not draining, the host running, the audit store ready, the tables ready
  or absent, and the identity source ready.
- **Prepare** the deployment with `scripts/prepare_databricks_app.py --embedded`, and name the
  release's authors with `--authors` (or `--no-authors`). It needs no
  renderer files. The stores binding must list `audit`, or the host refuses the deployment.
- **Provision** with the standalone host's `--provision` command before you deploy. The embedded
  host reads the same environment variables and never migrates.
- **Stopping.** `batten.serve` ends Batten's event streams, cancels running agent turns and refuses new requests on SIGTERM.
  A stream of your own must end within 10 seconds. If you run the server yourself, call
  `await batten.drain()` before it waits for open connections.

[`examples/embedded-host`](https://github.com/DocumentDrivenDX/batten/tree/main/examples/embedded-host)
is a small application with its `app.yaml`. It is tested on local PostgreSQL with fabricated
headers. It ran as an App on the dev workspace on 2026-12-15, past one hour and through a restart.

### Act as the signed-in person on Databricks

The host holds the person's forwarded token until it sends the last part of the response or sees
that the client has left, and for at most 15 minutes. It stops 30 seconds before the token says
it expires. Set `BATTEN_PERSON_TOKEN_SECONDS` (1 to 3600) to change the limit. A background task,
which runs after the response, cannot use the token. An agent turn can (below).

Databricks gives an App a person's token only for the user API scopes the App declares:

| Use | Scope |
|---|---|
| Governed data | `sql` |
| Files under the `person` authority | `files` |
| A model alias with identity `caller` | `model-serving` |

`GET /api/credentials` tells the signed-in person which of these the app uses and whether their
token has the scope: `granted`, `missing` or `unknown`. After you add a scope, people must consent
again. Databricks does not document how a token lists its scopes, so `unknown` is a normal answer
and the report blocks nothing.

The host passes the token to governed data itself. A files or ontology binding that you build in
operator code takes `ForwardedCredentials()` from `batten.hosting.databricks.identity`.

On 2026-12-15 an App with the `sql` and `model-serving` scopes reported both as `granted` on the
dev workspace, and read and wrote a Unity Catalog table as the signed-in person. Adding the scopes
to the App needed no administrator there.

### Run agents on Databricks

A release that declares `agents` and `model` gets Tether's web API at `/api/agent`, behind the
request gate. The operator binds it in code:

```python
bindings = DatabricksBindings(
    model=ModelBindingConfig({
        "assistant": serving_alias(
            "<endpoint>", Budget(500_000), model_limits,
            workspace="<workspace host name>", identity="caller",
        ),
    }),
    agents=AgentOperator(agent_binding, facts=FACTS),
)
```

`serving_alias`, `AgentOperator` and `DatabricksBindings` are in
`batten.hosting.databricks.embedded`. Install the `serving` extra of `novirhyza-batten-local`.

- **Sessions** need an agent schema in the stores binding, `"agent": {"schema": "batten_agent"}`.
  `stores-migrate` creates it. List `model` in `components` too, so every instance shares one budget.
- **Who calls the model.** Each call carries the token of the person who started the turn, so an
  agent's alias must be bound with `identity="caller"`; the host does not start otherwise. Without
  a live token the call is refused; the app's identity is never used instead.
- **How long a turn has the token.** A turn runs after the request that started it has been
  answered, so it keeps that request's token until the turn ends.
  Nothing else that the request started keeps it. The same limits apply, counted from
  the request: 30 seconds before the token expires, or `BATTEN_PERSON_TOKEN_SECONDS`. A later model
  call or tool is then refused, and the person sends another message to go on.
- **A session about one resource.** In an embedded host, start it from your own route:
  `await batten.start_session(request, "<agent>", {"workspace": [workspace_id]})`. Resolve the id
  from your data first. Your `AgentOperator(authorize=...)` hook then gets `session_id` and `held`
  at every gate, and must return true only while the person may still use what the session holds.
  A browser cannot set this, and a session it creates itself holds nothing, so refuse an empty
  `held` if every session must have a subject.
- **Two instances.** A person can read and follow a session from any instance. Only the
  instance that runs the turn streams the answer as it is written; the others show each step once
  it is saved.
- **Stopping.** SIGTERM ends the event streams and cancels a running turn, which is recorded as
  `cancelled`. An operator who builds the standalone app with bindings serves it with
  `serve(app, port, app.state.drain)`, from `batten.hosting.databricks._server`. If an instance dies, its turns become `interrupted`
  within about 30 seconds of their lease ending, the next time the person uses the app, and can be
  resumed.

- **Reconnecting.** The Apps proxy ended an event stream after 301 seconds. A client must follow
  again from the last event id it saw; the turn goes on meanwhile. Either instance can answer.

It is tested on local PostgreSQL with a fabricated endpoint. On 2026-12-15 it ran on the dev
workspace: two Apps on one Lakebase database, a Claude serving endpoint called as the signed-in
person, a streamed turn that called a tool, and a follow that lasted past the proxy's limit. One
person took part.

### In general

Batten closes owned resources in reverse dependency order. It leaves borrowed services open. Incomplete cleanup remains visible instead of reporting a completed shutdown.

## Share infrastructure across applications

Shared hosting targets hundreds of applications using common declarative services. Each application retains its own authorization, resource allocation, diagnostic attribution and lifecycle.

Hosts enforce configured concurrency, limits and fairness. Application shutdown preserves other borrowers' services. Actual fleet capacity requires workload and failure-domain measurements.

Required telemetry remains host-controlled. An application cannot disable required capture, and capture loss stays visible. Graph interactions check declared capabilities and current target access.

## Carry attribution across placements

The host preserves the initiating user, authorized delegation and actual executor through background jobs and remote workers. Local fixtures exercise these boundaries without proving deployed identity.

OpenTelemetry covers system calls, while durable audit records decisions and uncertain effects independently of trace sampling. Missing required attribution or audit capabilities block execution.

### Keep the audit record on Databricks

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
read them, not change or remove them. How long to keep them is set by the client's record rules, at
least the longest engagement review: keep everything until then. Only the operator removes rows,
with the command below. The table is not filled on a host whose binding does not list `audit`, and the approval app does not
use it.

### Remove old audit rows

```sh
python -P -m batten.hosting.databricks audit-retention BUNDLE DEPLOYMENT \
  --as user:ana@example.com --older-than-days 2600
```

The command checks the `databricks-operator` lock and the installation marker like the other operator
commands, and connects as the provisioning login (`BATTEN_PROVISION_DATABASE_URL` or
`BATTEN_PROVISION_USER`). It deletes the rows of this deployment's application that are older than the
number of days you name, in one transaction with the row it leaves behind: an `audit_events` row with
`operation` `audit-retention`, `status` `removed` and `actor` the person named by `--as`. Its `frame`
holds the application, the database login, the period, the cutoff and the number of rows removed, and
its `at` is the time of the deletion. It is written even when nothing was old enough. A later run removes it only once it is older than that run's period. Rows of other applications are not touched. The append-only guard
is lifted for the deletion and back on before the transaction ends. No app, route or capability can
reach the command: it is not in the host's process, and the runtime login lacks the privilege.

### Export the audit record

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
or a stored record, the address checks of application egress apply to it.

A Databricks App can send the copy to Unity Catalog. Turn on the App's telemetry export and choose
its tables; Databricks then runs a collector inside the App that speaks gRPC only. Set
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
- **What the record does not show:** each separate check of one event (two to four are made), checks
  for an event that was never sent, and the checks of a heartbeat every 15 seconds. A refused check
  is always recorded.

A client that sends a W3C `traceparent` header joins its own trace to these records. The
header is never used as identity. Requests to your declared connections and to model providers
carry a `traceparent` of their own, so a service that records it can be matched to the call.

### Let an agent take longer turns

Tether reads a turn's result from its stored entries, at most `max_lookup_entries` of them (2,000
unless you set it) and at most `client_limits.max_read_bytes` in all (1 MiB unless you set it).
Under these defaults the bytes end it first, near 1,800 entries of the size below, so a turn of
fewer than 2,000 entries may already be too long. The default `max_steps` with one tool call in
each step fits both. A turn past either limit does its work, but the API answers 500 when its
result is read. Each step adds about 23 entries, and each further tool call in a step about 5.
Measured with Tether 0.4.1 on a small fabricated turn on PostgreSQL:

| Steps with a tool call | Entries | Bytes |
| --- | --- | --- |
| 13 | 326 | 0.18 MB |
| 19 (the default `max_steps` of 20) | 464 | 0.26 MB |
| 19, three calls in each step | 654 | 0.37 MB |
| 40 | 947 | 0.57 MB |
| 40, five calls in each step | 1,747 | 1.03 MB |
| 40, six calls in each step | 1,947 | 1.14 MB, past the default bytes |
| 40, seven calls in each step | 2,147 | 1.26 MB |

Raise both together in the operator's binding, the entries up to 10,000; raising one alone does not
let a longer turn be read:

```python
ClientLimits(max_lookup_entries=3_000, max_read_bytes=2 * 1024 * 1024)
```

The Databricks hosts open the agent store to match. On the local host, give the same limits to the
application, `LocalApplication(agent_schema=..., agent_client_limits=limits)`. Without them the
store reads 2,000 entries of a turn, and a binding that asks for more is refused at start.

Batten raises nothing else with it, so check these too:

- `client_limits.max_read_bytes` bounds the bytes of the same read (1 MiB in Tether). Entries of the
  size above, about 590 bytes each, reach it near 1,800, and sooner when names and ids are long. The
  messages of the result, tool results included, must fit in the same number of bytes. The store reads at most 4 MiB at once, whatever you set.
- A follower can replay the last 10,000 changes of a person, across their sessions. A turn makes nearly
  one change for each entry, so a follower that reconnects late in a very long turn may have to
  read the session again.
- `max_steps`, the model's context size and the alias's token budget still end a turn at their
  own limits.

On a host you compose yourself, give the store the same limits:
`agent_store(conninfo, client_limits=binding.client_limits)`.

## Choose execution placement separately

The design distinguishes in-process execution, child processes and remote workers. Each selected provider must support its placement; a mismatch refuses instead of silently relocating work.

Remote workers require a separately qualified transport, authority and recovery profile. Configuration syntax alone does not supply those guarantees.

## Deploy assets before startup

Operators review and apply asset deployment plans separately from application startup. Trusted receipts identify outputs; preparation checks their contracts, current access and readiness.

A deployed pipeline definition may still need an explicitly authorized initialization run before its tables are usable. Start and reload never provision, migrate or grant access.

Deployment ownership differs from client lifetime. Stopping or removing an application preserves persistent assets by default. External assets retain their producer's lifecycle owner.

## Keep authority explicit

Profiles contain typed settings and opaque resource references. Trusted host services resolve identity and credentials. Application declarations cannot select another tenant or grant themselves provider access.

[Use the deployment schemas](deployment-schemas.md) to pin a host profile and set environment-specific bindings. [Read the host profile contract](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md).

## Identity on Databricks

The deployed Databricks host takes the signed-in person from the headers Databricks Apps
forwards and checks them against the deployment's roster. A person may invoke an operation
only when they hold a role that the application declares for that action (`authorization` of
kind `roles`); an action with a `policy` authorization is left to the hosted worker. An
action that declares no `authorization` is refused for everyone, also as a job function. The
service principal is admitted only as the batch actor, for declared job functions. A person's
forwarded access token is held for the one request and handed to governed data for that
person's own call only; a batch actor gets none. Set `BATTEN_IDENTITY_VERIFICATION` to
`headers` (trust the proxy) or `token` (the workspace confirms the token belongs to the
person). Every refusal is the same 403; the audit log records `identity:refused` with a reason
class and never a header value or the token.

In `token` mode a person's workspace groups can grant roles. The environment's optional
`groupRoles` maps a group's SCIM id to declared roles (`[{"group": "123456789012345",
"roles": ["admin"]}]`); the groups come from the workspace's `Me` answer to the person's own
token, are re-read at most every 60 seconds, and without `admit` (below) a group never admits a person
who is not in the roster. If the read fails the request is refused. A group header from a client is ignored,
and `groupRoles` without `token` verification is refused at start. The `Me` read now has a
64 KiB cap (was 4 KiB), a 5 s total deadline and a stricter parse (a malformed `groups` list
fails verification); these apply to every `token`-mode deployment, including the approval
app. The effective roles (roster plus group-granted) reach the hosted worker's identity
input, its receipts and `/session`, so a `policy` authorization sees them; a receipt
records the roles held at the call, so a retry after a group change is a different identity.

On the Databricks hosts `/session` answers `actor` with `id`, `name`, `email` and `roles`, and
`attributes` when `groupNames` is set; nothing else is sent. A person's `key` is not sent.

### Let the worker see a person's groups

A prepared worker's rules read `user.groups`. Set `groupNames` in the operator's identity map
(beside `groupRoles`) and the host passes the person's groups to the worker as
`attributes.groups`, from the same `Me` answer. It applies only to a prepared worker: a
deployment that serves UMF tables has none, and its tables never see the list, so there
`groupNames` decides nothing (it only adds the list to what `/session` shows).

| `groupNames` | The worker sees |
| --- | --- |
| absent | no `groups` attribute |
| `[{"group": "123456789012345", "name": "editors"}]` | the id of every group, and the `name` of each listed one. `[]` gives ids alone |
| `"workspace"` | the id and the display name of every group |

The list is sorted and has no duplicates. A `name` starts with a lowercase letter and has up to 64
of `a-z`, `0-9`, `_` and `-`, so it can never equal an id; ids and names are each listed once.
The `workspace` form leaves out a display name that is empty, all digits, not printable or over
256 bytes, and still passes its id. With it, whoever can rename or create a workspace group can
change who a rule names. Prefer the list form.

- **Store the id.** Keep a group in a record as `GroupIdentity.id`, and compare it with
  `user.groups`; on Databricks that is the SCIM id, locally the group's one value. Use a mapped
  `name` only in the release's own rules.
- It needs `token` verification; the start is refused otherwise, and for a malformed `groupNames`.
- A person whose groups could not be read is refused. More than 1,000 groups is a failed read.
- A job's batch actor gets an empty list.
- The receipt identity has the list, so a retry with the same key after the person joined or
  left **any** group, or with `workspace` after a rename, is refused as `invocation_conflict`.
- On the local host a fixture actor that declares both `groups` and `attributes.groups` must
  declare the same groups, or the host refuses to start.

### Let a workspace group decide who may enter

Add `"admit": true` to an entry of `groupRoles`, and everybody in that group may use the
application, with the roles of their groups. Nobody has to be named, and `identityBindings` may be
empty:

```json
"groupRoles": [{"group": "123456789012345", "roles": ["member"], "admit": true}]
```

It needs `token` verification, a prepared worker or UMF tables, and a stores binding whose `components` list
`audit` and `identity` (run `stores-migrate`). `audit` keeps the record of each admission in the
database, because an App's own disk does not outlive a restart. The start is refused otherwise, for
`"admit"` with any value other than `true` (leave it out instead of writing `false`). With UMF tables a group admits only the people you
have [added](#add-a-person-to-installed-tables) with `tables-migrate --add-person`, and the host learns of them
when it starts again. Somebody in the group whom you have not added is refused, with `not_added` in the
record.

- **Choose the group with care.** Whoever can change its membership decides who gets in. Keep that
  with the operator and those the operator names, not with the application's administrator.
- **The roster says which workspace this is.** `Me` vouches for a person's user id and email, but
  not for the workspace part of the forwarded `<user id>@<workspace id>`. Where the roster has people,
  somebody a group admits must come with one of their workspace ids. With an empty roster, the host
  takes that part from the Apps proxy, as it does the email header.
- **The workspace must show the group.** The host reads only the person's own `Me`. A group that is not
  in that answer admits nobody.
- **Leaving the group ends access within 60 seconds** of the workspace reporting it. A call that is
  running then ends as `uncertain` if it changes data. An agent's turn ends at its next gate, and a
  session stream at its next event or 15-second heartbeat, also when nothing happens in it. Both
  read the workspace again with the token they still hold, so a person who stays in the group keeps
  them. When the token has gone, after at most 900 seconds, they end too. An open realtime channel ends at its next
  keepalive (15 seconds) after that, as `revoked`, and the audience `everyone` counts them.
- **The record has a row for each admission**, `identity:admitted`, about once a minute for somebody who
  is active, with the ids of the groups. A refusal is `identity:refused` with its reason.
- **A login belongs to the first person who used it.** The host pins it to their workspace user id.
  When the login passes to somebody else, or the same person comes back with a new user id, they are
  refused as `mismatch`. First remove what the old person was given: entitlement rows, then the
  application's own records. Then put the new user id on the roster, or release the pin as the
  provisioning identity:

  ```sh
  batten-databricks person-release BUNDLE DEPLOYMENT ana@example.com               # shows the pinned user id
  batten-databricks person-release BUNDLE DEPLOYMENT ana@example.com --user-id ID  # deletes the pin
  ```

  A running host may still admit the old person for up to 60 seconds. A login that was given access and
  never signed in has no pin. People on the roster are pinned at each start once `identity` is listed, so
  list it before you take somebody off the roster.
- **A notification to somebody a group admitted is refused**, because addresses come from the roster.
- **The App and its jobs need the same environment.** A job asking about somebody off the roster gets the
  error `not_known` ([jobs](jobs.md)).

This is tested with a fake workspace and local PostgreSQL 18, and not run on a workspace.

## Access records an application writes while it runs

A row rule can let a person read a record only when an access record names them (CONTRACT-035
rule 6). People must not write that record, so the application writes it as its own batch actor.
Declare the UMF table commands that may run that way, then call them from a hook:

```python
settings = {"batch_tables": {"writes": ["grant_access", "revoke_access"], "reads": ["list_grants"]}}

async def exclude_reader(call, context, proceed):
    # Check here that this caller may exclude this reader.
    batch = context.batch_tables()
    removed = await batch.write("revoke_access", {
        "document": {"string": call.inputs["document"]},
        "role": {"string": role_of(call.inputs["reader"])},
    }, key=call.key)
    return await proceed()   # record the exclusion as the caller
```

- **What it can do.** Only the listed commands. The model's batch policy still applies to each. A
  listed write is refused to anyone who calls it as an operation or through `TablePort`, whatever
  they are granted. The hook decides who may cause the write.
- **A read can serve both.** A listed read stays available to people as an operation or through
  `TablePort`: each needs the usual grant and gets only the rows their own row rules allow. The same
  command through `context.batch_tables()` gets the batch actor's rows.
- **`write`** returns the number of rows changed, which may be 0. It raises `BatchTablesError`.
  `uncertain` means the change may have been made; the same key asks again safely. Give each
  write of one command in a call its own key, for example one derived from `call.key` and the row.
  An empty key is `invalid`.
- **`read`** returns `rows` and a `cursor`. It sees what the batch role sees, which may be more than
  the caller sees, so compute with it and do not return it as it is.
- **Order.** Each batch write commits by itself. Remove access first and record a grant first, so a
  failure between the two leaves a person with less access, not more.
- **Audit and permission.** Each use, and each refusal, is recorded as
  `tables:batch:<command>` under the caller. With a
  permission ledger, each command is a request of its own, `tables/batch/<command>`.
- **Where.** `LocalRuntime` reads the setting from `capability_settings`. A host that builds
  `HostedTables` itself passes `batch=parse_batch_tables(settings["batch_tables"])` and binds
  `BatchTablesBindingConfig(tables.batch)`. Hand an execution `tables.provider`, never
  `tables.batch`, which checks nothing about the caller. Its login must be allowed to act as the batch
  role: an operator runs `batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE
  --grant-batch` once, and the tables do not open without it. The Databricks hosts bind it when the
  deployment serves UMF tables and its capability settings hold `batch_tables`.

## Relational data on Lakebase

The prepared worker ran on a workspace, as an App under its service principal, past one token's
lifetime (2026-12-15). `HostedTables` ran on a workspace on 2026-12-23, on a shared installation
over the DSN binding (SD-035 5.2); not yet on the Lakebase binding.
Everything else below was exercised only against a PostgreSQL 18 cluster that imitates
Lakebase (TLS, password tokens, a cold start).

The `app-data` binding in the pinned host document names its provider:

| Provider id | Settings | Meaning |
|---|---|---|
| `batten.postgres.prepared-worker` | none | the prepared worker on a PostgreSQL DSN (`BATTEN_DATABASE_URL`, `sslmode=verify-full`) |
| `batten.lakebase.prepared-worker` | `endpoint`, `host`, `database` | the prepared worker on Lakebase |
| `batten.umf_postgres.hosted` | `{"connection": "dsn"}` or `{"connection": "lakebase", "endpoint", "host", "database"}` | `HostedTables`, the `TablePort` provider over UMF |

For Lakebase the document pins which endpoint the app's service principal may mint credentials
for. At start `PGHOST`, `PGDATABASE` and `ENDPOINT_NAME` must equal the pin, `PGUSER` must be
`DATABRICKS_CLIENT_ID`, and `PGPASSWORD` or `BATTEN_DATABASE_URL` must be unset. The Apps runtime sets `PGHOST`, `PGDATABASE` and `PGUSER` for a database resource and not `ENDPOINT_NAME`: set it in `app.yaml` (run on the dev workspace, 2026-12-09). The cohort of a
Lakebase deployment includes `databricks-sdk` (`pip install novirhyza-batten-local[lakebase]`).

- **Credential.** `LakebaseCredentials` mints with `generate_database_credential`, caches the
  token for 45 minutes (5 minutes of margin under the documented hour) and asks for it again on
  every new connection; Lakebase checks expiry at login only. The token never reaches a log,
  error or audit frame.
- **Operator commands.** Every command that takes `BUNDLE DEPLOYMENT` checks the deployment document
  first. Set `BATTEN_ENVIRONMENT_SHA256` to its reviewed digest and `BATTEN_POSTGRES_RESOURCE` to the
  PostgreSQL resource it names, or the command is refused.
- **TLS.** Only `sslmode=verify-full`, against the locked `certifi` bundle, or the CA file in
  `BATTEN_LAKEBASE_CA_FILE` when the operator sets one; a deployment sets nothing to connect.
  There is no downgrade: an unreadable bundle refuses the start, and a certificate that does not
  verify stops it with `database_certificate_unverified`.
  Run `batten-databricks lakebase-probe BUNDLE DEPLOYMENT` to learn which verifies.
  The probe connects as the App does, so it also needs the App's variables: `PGHOST`, `PGDATABASE`,
  `PGUSER`, `ENDPOINT_NAME` and `DATABRICKS_CLIENT_ID`.
- **Scale to zero.** A connection that fails before any statement is retried three times
  (about 250 ms, then 1 s) and then reported as `unavailable`, for a write too, because nothing
  was sent. A failure after the first statement stays `uncertain`; recover by key with
  `phase="observe"`.
- **Connections.** One host process opens at most 16: half for calls on the application's data,
  half for the pool its capability stores share. With an agent schema each gets a third, and the
  agent store the last. `BATTEN_DATABASE_CONNECTIONS` changes the total (2 or more, or 3). A call over the limit waits its turn. Several instances multiply the total. The
  approval app and a job run have pools of their own and do not read this variable.
- **Provisioning** (operator credentials, never at startup): `--provision ROLE` makes every
  schema in one order: the login role if asked, the application's schema, the stores schema,
  the agent schema if the stores binding names one, then the link from the application to the
  stores. Each step logs in with a password asked for at that moment. Set
  `BATTEN_PROVISION_DATABASE_URL` to a DSN, or on Lakebase set `BATTEN_PROVISION_USER` to the
  provisioning role and log in to the workspace as that identity; not both. `stores-migrate`
  runs the stores and agent steps alone, for a later release. Give it one `--login` for the App and
  another for the role that runs `batten-databricks permissions`; without the second, that command
  answers `store role membership missing`. `--provision ROLE --check` reports
  what the provisioner may do as codes; `--create-login-role CLIENT_ID` makes the service
  principal a role (Lakebase only); `--adopt-roles` verifies guard roles an operator created
  elsewhere, with exact attributes, instead of creating them. The runtime role may `SET ROLE`
  to `batten_guard_runner` but inherits nothing from it. The same holds for `batten_guard_batch`
  when the release declares entitlements, and only then.
- **Agent sessions.** `"agent": {"schema": "batten_agent"}` in the stores binding's settings keeps
  Tether's session store (CONTRACT-033) in a schema of its own in the same database. It needs the
  `tether` extra. The host opens it at start, refuses one that is missing or at another revision,
  and never migrates it.
- **Tables (`HostedTables`).** `tables-prepare` builds a migration and its matching table binding;
  [Install UMF tables](#install-umf-tables) and [Upgrade UMF tables](#upgrade-umf-tables) have the
  whole sequences.
  Run it in the [operator environment](#the-operator-environment). Pass `--prepared-migration FILE --artifact-sha256 A --binding FILE
  --binding-sha256 B --approve-digest D` to `tables-migrate BUNDLE DEPLOYMENT --login ROLE`.
  For initial installation, add `--install --config FILE --config-sha256 C`. The config
  contains `people` and `memberships`, and the runtime login already exists. For upgrades,
  add `--expected-head H`. A model with seed rows is refused, and the refusal names the seed set:
  prepare the migration from a model without seed sets and add the rows through the application's
  operations. Use independently reviewed hashes for the files and plan.
  Both paths commit the installation reference in the database transaction. A retry
  after losing the response requires the known committed head in `--expected-replay-head`.
  On Lakebase the configuration must also name what the platform owns (below).
  The host material (cursor and outcome secrets, 64 bytes) comes from
  `BATTEN_HOST_MATERIAL`, base64url. Serving them is described below.
- **One Lakebase branch per Batten application.** The guard role names are fixed and roles are
  shared by every database of a branch.
- **No permission key.** Nothing here can be requested by an application; minting a credential
  is host plumbing and the endpoint is approved by pinning the host document.

### The installation marker

A database says which installation it is. `batten_installation.marker` holds one row: an
`installation` UUID minted at the first install, the documents' PostgreSQL `resource`, the
`database` name, the `store_schema` and the permission `ledger` name. `batten_installation.releases`
holds one row for each (application, revision, environment digest) an installation was moved to.
The provisioning role writes them; the commands that write them grant read access to the `--login` roles (or the `--provision` role) they were given.

Every operator command that reaches a database admits the documents, connects as they say, and
compares them with the marker before it reads or writes anything else. It refuses with:

- `installation_unmarked`: the database holds no marker. Run `stores-migrate`, `tables-migrate
  --install` or `--provision` against it with the documents of the installation it belongs to.
- `installation_mismatch: <field>`: `resource`, `database`, `store_schema` or `ledger` differs from
  what the documents (or, for `permissions`, `--schema` and `--ledger`) say, or the release of the
  documents is not in `releases` (`release`). Nothing was read or written.

The commands that move an installation to a release write the marker when it is absent, refuse when it
names another resource, database, store schema or ledger, and record the release when they succeed:
`stores-migrate`, `tables-migrate` with `--install` or a prepared upgrade, and `--provision` (not
`--provision --check`). The others only check: `permissions` (every subcommand), `platform`,
`receipts-prune`, `audit-retention`, `person-release`, `tables-migrate` with `--add-person`, `--add-key`,
`--remove-key` or `--grant-batch` (these also require the release), and `tables-migrate` planning
(marker only). `tables-prepare` and `job-definitions` reach no database and check nothing;
`lakebase-probe` and the host's own start are the App's profile. A database that holds an installation
from before the marker gets one the next time `stores-migrate`, `tables-migrate` or `--provision`
runs against it.

Two empty databases installed from the same documents each get a marker with the same resource name:
the marker tells a database from another installation's, not two installations of one set of documents.

### The operator environment

The App and the operator's commands check different locks ([ADR-025](../../02-design/adr/ADR-025-operator-commands-run-in-a-locked-operator-profile.md)).
The App, an embedding application, `job` and `lakebase-probe` check `databricks-apps`.
`tables-prepare`, `tables-migrate`, `stores-migrate`, `job-definitions`, `platform`,
`receipts-prune`, `audit-retention`, `person-release`, `permissions approve-release` and `--provision` check `databricks-operator`: the App's set
plus the `umf-migration-runtime` release wheel (the App's set already carries `umf-codegen` and
`umf-weft`, which serving tables imports), on Linux x86_64, Linux aarch64 or
macOS arm64 with Python 3.11. The App's lock covers Linux x86_64 and Linux aarch64, so `job` and the
operator's commands install and pass their check on either machine type that serverless compute
picks. Neither environment passes the other's check, and the application's
own wheel is refused in the operator's.

1. Give the preparation `--operator-install FILE`, a path outside the App source directory. It
   writes the operator's install file beside the App's: Batten's own wheels from `--wheels` (or
   PyPI) and the operator's lock.
2. Download `umf_migration_runtime-0.10.24-py3-none-any.whl` from UMF's GitHub release
   `umf-v0.10.24` into a folder of its own. The install file holds its hash.
3. Install with pip, from the App source directory (the file names `./wheels/<file>`). uv records no
   archive hash for a local wheel, so Batten's own would be refused.

   ```sh
   python3.11 -m venv "$OPERATOR"
   cd "$APP_SOURCE" && "$OPERATOR/bin/pip" install --find-links RUNTIME_FOLDER -r FILE
   ```

4. Run every command as `"$OPERATOR/bin/python" -P -m batten.hosting.databricks COMMAND ...`. The
   `batten-databricks` script puts its own folder on `sys.path`, which the check refuses.

### Install UMF tables

`tables-migrate --install` takes a prepared migration and a table binding. `tables-prepare` builds
both from the admitted release. It reaches no database and reads no credential, so it can run on
another machine than the install.

1. Prepare the deployment with `scripts/prepare_databricks_app.py`, naming the release's authors
   with `--authors user:<address>` (`--no-authors` for none: the stop on an author approving their
   own release is then off). Every `batten-databricks` command
   that takes `BUNDLE DEPLOYMENT` admits the release again, and needs the same two variables as the
   App. Without one, it is refused and names the variable.

   ```sh
   export BATTEN_ENVIRONMENT_SHA256=...   # the digest the preparation script printed
   export BATTEN_POSTGRES_RESOURCE=postgres:...   # the resource given to that script
   ```

2. Write the UMF deployment configuration, for example `configuration.json`. `groupRoles` has one
   entry for each group the model declares. Batten passes this object to UMF unchanged. On Lakebase it
   must also [name what the platform owns](#name-what-the-platform-owns-for-umf).

   ```json
   {
     "module": "approval",
     "schema": "approval_app",
     "ownerRole": "approval_owner",
     "personRole": "approval_person",
     "batchRole": "approval_batch",
     "groupRoles": {"reviewers": "approval_reviewers"}
   }
   ```

3. Build the two files in the [operator environment](#the-operator-environment). A file
   that exists is never replaced. The command prints `artifact-sha256`, `binding-sha256` and
   `approve-digest`, named after the options they go to.

   ```sh
   batten-databricks tables-prepare BUNDLE DEPLOYMENT --configuration configuration.json \
     --prepared-migration migration.json --binding binding.json
   ```

4. Have someone read `migration.json` before you use the digests. It holds the SQL that will run
   (`steps` in its one plan) and the configuration (`next.configuration`).
5. Write `roles.json` with exactly `people` and `memberships`, and take its SHA-256.
   `people` gives each person a database role of their own; `memberships` lists the people in each group.

   ```json
   {
     "people": {"user:ana@example.org": "approval_ana", "user:ben@example.org": "approval_ben"},
     "memberships": {"reviewers": ["user:ben@example.org"]}
   }
   ```

6. Install, in the operator environment, as the provisioning identity
   (`BATTEN_PROVISION_DATABASE_URL`, or on Lakebase `BATTEN_PROVISION_USER`). If the deployment has a
   stores binding, run `stores-migrate` first, or after this step with `--platform-extension`
   ([which order](#two-orders-on-lakebase)).

   ```sh
   batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --install \
     --prepared-migration migration.json --artifact-sha256 A --binding binding.json \
     --binding-sha256 B --approve-digest D --config roles.json --config-sha256 C
   ```

7. If the release declares entitlements or `batch_tables`, run `tables-migrate BUNDLE DEPLOYMENT
   --login ROLE --grant-batch`.

- **No seed sets.** Both commands refuse a model that declares one, and name it. The installed model
  must be the release's, so release it with `"seedSets": []`.
- **Keep the files.** Keep the release's model and `migration.json`. The next upgrade is built from them.

### Install on the shared person role

A table installation is either per-person, as above, or shared (SD-035): one database role for every
person, and the host signs each call with who it is for. Nothing converts one into the other. The
Databricks host and the local host serve a shared installation (below).

- **Configuration.** Add `"identityProfile": "umf.signed-identity/0.1"` and `"identityHostLogin"`, the
  runtime login, the one `--login` names. `groupRoles` is `{}`: the first shared release of UMF refuses
  group rules and `currentPrincipal`, so the model uses `owner`, `allow`, `deny`, `via` and `related`
  rules. Name no `identityBatchLogin`: the runtime login does batch work too. On Lakebase, also put
  `databricks_superuser` in `identityKeyReaders`; its members can read the key, and so sign as anyone.
- **`roles.json`** is `{"people": {}, "memberships": {}}`. Nobody gets a role of their own.
- **The key.** Add `--identity-key-file PATH`, a file only its owner can read, for a local host, or
  `--identity-key-secret SCOPE/KEY`, a Databricks secret written with your workspace sign-in. The install
  generates a signing key and writes it to the installation's key table and to that store, before the
  commit; if either write fails, nothing is installed. The key is never printed. The command prints the
  head and `identityKey`, with the key's id and a fingerprint (a SHA-256 of the key under a fixed label).
- **What it grants.** The runtime login may act as the person role and the batch role, with `SET` and
  nothing else. UMF then checks that it, the person role and the batch role cannot read the key.
- **It refuses** `shared_profile` (people named, `--login` is not `identityHostLogin`, an
  `identityBatchLogin`, or no key store), `identity-key-logged` (the session's logging settings could
  record the key; turn statement, duration and sampled logging with parameters off for the provisioning
  identity), `identity-login-invalid`, `identity-key-exposed` and `identity_key_store_failed`.
- **`--add-person`** refuses with `shared_profile`.
- **Change the key** in two commands, as the provisioning identity:

  ```sh
  batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --add-key --identity-key-file PATH
  batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --remove-key OLD_KEY_ID
  ```

  `--add-key` adds a new key beside the old one and then replaces the store's key; if the store refuses,
  the new key is removed again. Values signed with the old key still verify. Start every host instance
  again, then run `--remove-key` with the old id. It refuses `unknown_key` and `last_key`.

**Serve it on Databricks.** Add `"identity": "shared"` to the hosted PostgreSQL binding's settings in the
deployment document, beside `"connection"`, and list `audit` and `identity` in the stores binding. Give the
App the key in `BATTEN_IDENTITY_KEY`, from an App secret resource on the secret `--identity-key-secret`
wrote; never put the value in `app.yaml`, the document or a command line. A job of the same
deployment (`batten-databricks job`) needs `BATTEN_IDENTITY_KEY` too, from the same secret: it signs its
batch work as the application and serves no person. The host then:

- signs each table call for the admitted person, by their permanent id (`workspace-user:<workspace user
  id>`, or `invited:<32 hex>` for an invited person) and their roles, and batch work as the application;
- writes `identity:first_admission` and the person's `people_seen` row in one transaction on their first
  call, and refuses the call if it cannot;
- lets an admitting group admit anybody in it, with no `--add-person`, and allows invitations;
- logs the key id and fingerprint at start, never the key.

The start is refused when the field and the key do not go together (`BATTEN_IDENTITY_KEY required`, or
set without the field), when the installation is not shared, when the key is not one of the
installation's, when the runtime login can reach the key table, and when the installation maps a group to
a role. **A host reads the key only at start:** after `--add-key`, update the secret if you named a file,
restart every instance, and only then run `--remove-key`.

**Who can sign.** The application's own code runs in the host's process, so it can read
`BATTEN_IDENTITY_KEY`, as it can the host material and the ledger key. With the key it could sign a table
call as anybody. Deploy only release code you trust with every person's rows; the same holds for the local
host's `identity-key` file.

**On Lakebase the host login is a password login.** Lakebase gives the login it makes for an App's
database resource the `REPLICATION` attribute, which nobody can take away, and UMF refuses it as a host
login (`identity-login-invalid`): a replication login can stream every committed change, the key's row
included. So:

1. Turn on PostgreSQL password logins for the project (`enable_pg_native_login`; it is off by default):
   `databricks postgres update-project projects/PROJECT spec.enable_pg_native_login --json
   '{"spec": {"enable_pg_native_login": true}}'`.
2. As the provisioning identity, create the login with nothing but `LOGIN`:
   `CREATE ROLE notebook_host LOGIN NOREPLICATION NOSUPERUSER NOCREATEROLE NOCREATEDB NOBYPASSRLS`. Then give
   it a long random password, generated inside a job in the workspace and written straight to a secret;
   never print it. On **Lakebase** the provider accepts only a plaintext password in `ALTER ROLE` (a SCRAM
   verifier is refused with `Neon only supports being given plaintext passwords`), so the provider receives the
   password in plain text, and a copy in its logs cannot be ruled out; the operator cannot inspect them.
   `sql.Literal` puts the value into the statement text, and a statement that fails is logged with its full text by
   default (`log_min_error_statement = error`). So run it only inside a job: never in a notebook cell, a shell or
   `psql`, and never pass the password as a job parameter or print it. Rotate it at once if the statement failed or
   the value was printed or typed anywhere. With psycopg:

   ```python
   password = secrets.token_urlsafe(32)
   db.execute(sql.SQL("ALTER ROLE notebook_host PASSWORD {}").format(sql.Literal(password)))
   ```

   On **local PostgreSQL** keep the client-side SCRAM verifier, which keeps the password out of the statement:

   ```python
   verifier = db.pgconn.encrypt_password(
       password.encode(), b"notebook_host", b"scram-sha-256"
   ).decode()
   db.execute(sql.SQL("ALTER ROLE notebook_host PASSWORD {}").format(sql.Literal(verifier)))
   ```

   Do not try the platform's roles API for this. On Autoscaling projects a role made through it gets a password
   the platform generates, but the role carries `REPLICATION`, which neither `ALTER ROLE` (the role belongs to the
   control plane) nor the API can remove. UMF's install check would refuse such a login as the host login because
   of its `rolreplication`, which the trial read from the catalog on a throwaway project on 2026-12-25; no UMF
   install was run against it. The login created in SQL, as above, stays the route.
3. Put the whole connection string in that secret: `host`, `port`, `dbname`, `user`, `password`,
   `sslmode=verify-full` and `sslrootcert=/etc/ssl/certs/ca-certificates.crt`.
4. Bind the data with the DSN binding, `{"connection": "dsn", "identity": "shared"}`, and name the login as
   `identityHostLogin` and as `--login` of both `stores-migrate` and `tables-migrate`. Provision with
   `BATTEN_PROVISION_DATABASE_URL`, for example with a credential your workspace sign-in mints;
   `BATTEN_PROVISION_USER` needs a Lakebase pin.
5. Give the App **no database resource**, only secret resources: `BATTEN_DATABASE_URL` from the connection
   string's secret, `BATTEN_IDENTITY_KEY`, `BATTEN_HOST_MATERIAL` and, with `permissions`,
   `BATTEN_LEDGER_KEY`. A database resource would give the App's own identity a replication login again.
   A job of the deployment needs `BATTEN_DATABASE_URL` from the same secret.

**Rotating the password is a short outage.** The host reads the secret at start and opens a connection for
each call, so from `ALTER ROLE ... PASSWORD` until a new deployment of the App, every call answers `503`
(`unavailable`). Write the new password to the secret and change it in the database in one step, then
deploy the App at once; on the dev workspace the calls failed for about 27 seconds. UMF names exactly one
`identityHostLogin`, so two logins cannot overlap yet.

This needs the `umf-migration-runtime` wheel of UMF 0.10.24 or later, which can write the key; it is a
release asset of the UMF release, not on PyPI, so check it against the release's `SHA256SUMS`. It ran on
local PostgreSQL 18 with Lakebase imitated, and on the dev workspace on 2026-12-23 with one person, the
password login above and the key in a Databricks secret (SD-035 5.2). It ran again on 2026-12-25 on the
[shared-notes example](../../../../examples/shared-notes/README.md), still with one person.
`--identity-key-secret` writes the secret with `WorkspaceClient()` in the command's own process. A child process
of a serverless job cannot sign in by itself, and the install stops with `identity_key_store_failed`, leaving
nothing installed. Give the child `DATABRICKS_HOST` and `DATABRICKS_TOKEN` in the `env=` of that one subprocess
call only: the job's own token from its client, never a personal one, never in `os.environ`, a command line, a
file or a job parameter, and print nothing from that environment. The same holds for `--add-key` with a secret.
That two people see only their own rows is shown by the native tests, not on a workspace. Invitations on a shared installation have not run end to end on the Databricks
host: the start allows them, and the door and signing are each tested, but no test has an invited person
join and then call the tables there.

**Serve it on the local host.** `batten run BUNDLE --init --shared`, or
`LocalRuntime.initialize(shared=True)`, makes a new data directory on the shared profile: the application's
configuration gains `identityProfile` and the host login `batten_tables_host`, nobody is named, and the key
goes to `<data>/identity-key`, readable by its owner only. A configuration with group roles is refused.
Without the flag nothing changes, and an existing data directory is never adopted. The host then:

- refuses to start if `identity-key` may be read or changed by anybody but its owner, or if the host login
  can reach the key table, and connects as that login;
- gives each development identity a permanent id `local:<32 hex>` the first time it starts with it, on either
  profile, kept in `deployment.json`; `LocalRuntime.person_id(login)` returns it after `open`, entitlement rows
  and a realtime publish `to=` name it, and on a shared installation the host signs its table calls for it; an invited person signs as their `invited:` id;
- keeps `audit` and `identity` in the `batten_store` schema of the local cluster, commits every audit
  frame there first, and records each first admission there at the person's first operation, where the
  Databricks host records it at the gate.

Only the local host signs a `local:` id. For an invited person to call a table command, the invitation
grants name it as `tables.<operation>` beside the operation itself.

### Two orders on Lakebase

On Lakebase, with `vector` in the stores binding, two orders work. Use the first when you can, because it
needs no later change.

Stores first:

1. `stores-migrate BUNDLE DEPLOYMENT --login ROLE --platform-extension vector`
   ([what that accepts](vector-search.md)).
2. `tables-prepare`, with the platform's three functions, its three roles and
   `"toleratedExtensions": ["vector"]` in the configuration.
3. `tables-migrate --install`.
4. `tables-migrate --grant-batch`, if the release needs it (step 7).

Tables first:

1. `tables-prepare`, with the three functions and the three roles, without `toleratedExtensions`. An
   extension that is named but not there yet is refused (`tolerated-extension-invalid`).
2. `tables-migrate --install`, and `--grant-batch` if the release needs it.
3. `stores-migrate` with `--platform-extension vector`. The host goes on, but table upgrades are
   refused from here.
4. [Add `vector` to the list](#change-the-tolerated-lists-later) before the next table upgrade.

Give `--platform-extension vector` to every later `stores-migrate` too.

A rehearsal on a Lakebase test project ran both orders, with a build of UMF from just before 0.10.21,
empty tables and no App. Installs, host reads and a later upgrade that adds a column passed. Two parts were
not Batten's commands then: the files for the upgrades, and the change of the list in the second order.
A rehearsal is not a recorded result; that run remains.

### Add a person to installed tables

Each person needs a database role of their own. The people in `roles.json` get one at installation.
To add one later, run as the provisioning identity, the one that installed the tables:

```sh
batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE \
  --add-person cam@example.org --user-id 1234567890 --group reviewers
```

- **Who may be added.** Somebody the approved environment would let in: on the roster with this
  workspace user id, or, where a group admits, anybody off the roster. The gate still checks the group
  at every sign-in.
- **What it does,** in one transaction: a role named `<module>_u<user id>`, never the login, so a login
  that passes to somebody else cannot name the old person's rows; the person role and each `--group`'s
  database role (a group name of the UMF configuration's `groupRoles`); the runtime login's right to act
  as it; the installation's list of people; a row in `batten_tables.people_added` with the login, user id,
  role, groups, time and the session user who added them. Then UMF checks the whole role set. Any
  refusal changes nothing.
- **Again** for the same person, user id and groups, it prints `unchanged` and changes nothing. It does
  not grant again what you revoked by hand, so `unchanged` does not mean the host may use the role. If
  the record and the role are there but the person is missing from the installation's people, it puts
  them back and prints `repaired`.
- **It refuses** `not_admissible`, `malformed`, `unknown_group`, `collision` (the login, user id or role
  name is already used, also by the people installed with the tables), `limit` (1,024 people),
  `not_runtime_login` (`--login` is not the login these tables were installed for),
  `runtime_login_too_strong` (the runtime login is a superuser, may create roles or administers any table
  role, a group role included; it must not) and `not_permitted` (this identity may not create or grant the role, for example
  where the roles were adopted at installation).
- **A login can be given to one person only.** If the roster later gives an added login another
  workspace user id, the host does not start: the new person would act as the first one's role and read
  their rows. Put the right user id back on the roster.
- **Restart the host** afterwards. It reads the people when it starts. Before that, somebody a group
  admits is refused with `not_added` in the record, and a roster person gets `unavailable` at each table
  call. No new release is needed.
- **Upgrades** check the added person as any other.
- **Removing a person is not built.** Take them off the roster or out of the group. To make sure the host
  cannot act as the role, `REVOKE <role> FROM <runtime login>` as the provisioning identity and restart.
  Do not drop the role: stored rows name it. The command goes on working: for that person it prints
  `unchanged` and grants nothing again.
- **Logins are compared exactly.** `Dan@example.org` and `dan@example.org` are two people to the gate and
  to the command; they share no rows. Use the login exactly as the workspace forwards it.
- **A replayed install** (`--install --expected-replay-head`) is refused once somebody was added: the
  install it would replay is done.
- **A mistyped login** (the gate compares the email exactly) holds the user id, so the corrected login is
  refused as `collision`. Nobody can sign in with the wrong login, so its role names no row. As the
  provisioning identity, in one transaction: `SELECT pg_advisory_xact_lock(1952542053, 1)`;
  `REVOKE <role> FROM <runtime login>`; delete its row from `batten_tables.people_added`; remove the
  login from `people` in `batten_tables.installation`; `DROP ROLE <role>`. Then add the right login.
  Do this only for a role that no row names.

This ran on local PostgreSQL 18 with Lakebase imitated, and not on a workspace.

### Upgrade UMF tables

An upgrade changes installed tables to the model of a new release. Each upgrade's file holds every
earlier migration too, and UMF compares them with the history in the database.

1. Make the new model. Put the field of a new column at the end of the module's `elements`, and name it
   in the record's `members` and the table's `columns`. UMF refuses a field put among the existing
   ones, and a new model without a change.
2. Prepare the new release and set the two variables as for the install. `BATTEN_ENVIRONMENT_SHA256`
   is now the new release's.
3. Build the two files. `old.umf.json` is the model that is installed, and `migration.json` is the file
   of the last install or upgrade. Use an id that no earlier migration has, and the same
   configuration. The [tolerated lists](#change-the-tolerated-lists-later) change in a migration of
   their own.

   ```sh
   batten-databricks tables-prepare BUNDLE DEPLOYMENT --configuration configuration.json \
     --previous-model old.umf.json --previous-migration migration.json --migration-id 002 \
     --prepared-migration migration-002.json --binding binding-002.json
   ```

4. Have someone read `migration-002.json`. The SQL that will run is in `steps` of its last plan.
5. Get the database's head, as the provisioning identity. This changes nothing. `plan.json` names the
   new model: `{"model": "new.umf.json"}`.

   ```sh
   batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --plan \
     --previous-model old.umf.json --migration-id 002 --config plan.json
   ```

   It prints `digest`, `head` and `tolerated`, which is empty here. `digest` must be the `approve-digest` of step 3. If it is not, stop.
6. Take a physical restore point: a Lakebase branch or point-in-time restore, and on a local PostgreSQL a
   physical base backup, for example with `pg_basebackup`. A logical dump (`pg_dump`) and restore cannot
   be started: the start check of the head view fails with `head-view-catalog-mismatch`.
7. Upgrade. `A`, `B` and `D` are from step 3, and `H` is the `head` of step 5.

   ```sh
   batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE \
     --prepared-migration migration-002.json --artifact-sha256 A --binding binding-002.json \
     --binding-sha256 B --approve-digest D --expected-head H
   ```

8. Deploy the new release. From step 7 until then the old one answers table calls with `unavailable`,
   and does not start again.

`tables-prepare` refuses the same things as for an install, and a previous migration that does not end
at the previous model. This ran on local PostgreSQL 18 only, with two upgrades in a row.

### Serve UMF tables

With the provider `batten.umf_postgres.hosted`, the standalone and the embedded host answer the
model's own table operations: read, insert, update and delete, with UMF's row policies. There is
no worker. The standalone host still needs the page files `app.js` and `app.css`. The release is a table-only `.bab` (`batten.bundle/1`), and its manifest
says who may call what:

```json
{
  "format": "batten.bundle/1",
  "application": {"id": "...", "sha256": "...", "path": "application.umf.json"},
  "authorization": {
    "list_requests": {"kind": "roles", "roles": ["requester", "approver"]},
    "submit_request": {"kind": "roles", "roles": ["requester"]}
  }
}
```

An operation with no entry is refused for everyone, and preparation and start both name it. The
deployment pins the whole bundle by digest, so a grant can come only from a new release. `policy`
is not accepted here, because no worker would decide it.

1. Prepare with `scripts/prepare_databricks_app.py`, and the `batten.umf_postgres.hosted` binding in
   the host document. Preparation prints the deployment's digest. Set `BATTEN_ENVIRONMENT_SHA256` to
   it and `BATTEN_POSTGRES_RESOURCE` to the resource you gave preparation, for the commands below
   and for the host. Each refuses a deployment that does not match.
2. Run `stores-migrate` when the deployment has a stores binding. Do this first: it closes the
   functions of pgvector, which would stop the next step. With `--platform-extension` it leaves them
   open, and the next step must name the extension. On Lakebase [the other order](#two-orders-on-lakebase)
   works too.
3. [Install the tables](#install-umf-tables). The keys of `people` are the subjects the host gives
   people, `user:<email>`. A person in the roster but not there gets `unavailable` until you
   [add them](#add-a-person-to-installed-tables).
4. Set `BATTEN_HOST_MATERIAL` from a secret, the same value on every instance. A cursor made under
   one value is refused under another.

The host never installs or upgrades. It does not start when the tables are missing or the installed
model is not the release's. Each call uses one connection from the application's share of the limit.

A change needs a UUID as its key. The same key again returns the first result. An update or delete
that finds no row the person may change is `precondition_failed` with the code `no_row`.

- **Jobs need operations of your own.** A deployment with UMF tables and jobs is refused unless its
  release [declares its own operations](#jobs-over-umf-tables).
- **On Lakebase** the configuration must [name what the platform
  owns](#name-what-the-platform-owns-for-umf), pgvector included.

The hosts are tested on local PostgreSQL 18 only, with the stores and agent schemas in the same database.

### Name what the platform owns for UMF

On Lakebase UMF refuses to install tables (`external-authority-present`, `privilege-mismatch`) until
the operator accepts three things the platform does. Name them in the UMF deployment configuration, the
object that holds `schema` and `ownerRole`. The role names here are made up:

```json
"toleratedFunctions": [
  "public.grant_all_on_new_sequences()",
  "public.grant_select_on_new_objects()",
  "public.grant_usage_on_new_schema()"
],
"toleratedGrantees": ["platform_admin", "platform_gateway", "platform_reader_16408"],
"toleratedExtensions": ["vector"]
```

- **`toleratedFunctions`**: the platform's own functions that every role can execute. Only `plpgsql`
  functions that return `event_trigger` can be named. Nobody can call them directly.
- **`toleratedGrantees`**: the roles those functions grant rights to on every new object. On Lakebase they
  are `databricks_superuser`, `databricks_gateway` and `databricks_reader_<oid>`. **Read the names from
  the database each time** (`SELECT rolname FROM pg_roles`). The reader role's name ends in the
  database's oid (`SELECT oid FROM pg_database WHERE datname = current_database()`), so it can differ per
  database.
- **`toleratedExtensions`**: extensions whose functions every role can execute because the platform owns
  them. Leave it out when the database does not have the extension yet, or will not: a name that is not
  there is refused ([the two orders](#two-orders-on-lakebase)).
- **Where it goes.** For `tables-migrate`, in the file given to `tables-prepare --configuration`. It is
  then inside the artifact whose digest you approve, under `next.configuration` of the plan, so read it
  there first. For `batten tables-install`, in `configuration` in the `--config` file too.
- **Exact names only**, in ascending order; a function as PostgreSQL prints it, with its argument types.
  A pattern, an empty list, or a name that does not exist is refused. Batten has no default list and adds
  no name.

Leave out `toleratedFunctions` and the install is refused with `external-authority-present`; leave out
`toleratedGrantees` and it is refused with `privilege-mismatch`.

Two more facts bite when you deploy a host App:

- An App keeps its virtual environment between deployments, and pip does not reinstall a local wheel
  whose version is already installed. Restamp the wheels with a fresh version on every build, as
  `scripts/workspace_host_build.py` does.
- Any request other than `GET` or `HEAD` through the Apps proxy needs exactly one `Origin` header equal to the
  App's origin (`BATTEN_APP_ORIGIN`), or the host refuses it with `origin`.

What you accept:

- **The platform's superuser role holds every right on the application's tables, with grant option.** It
  can change UMF's audit rows, empty any table (row rules do not limit `TRUNCATE`) and let other roles do
  so. Its gateway and reader roles can read the tables.
- UMF does not check what a named function does or who changes it later, and does not report a right the
  platform adds for a named role.
- Every application role can execute the functions of a named extension, also those an update adds.

An ordinary upgrade keeps the installed lists. When the platform later does more than they say, the next
upgrade is refused until you [change the lists](#change-the-tolerated-lists-later). A new function or
extension does not stop the host. A grant to a role that is not named does: a running host goes on, but
no host starts.

This is tested on local PostgreSQL 18 with the platform's functions, roles and extension imitated, and
[rehearsed on Lakebase](#two-orders-on-lakebase). A recorded workspace run remains.

### Run an application's own operations

An application whose operations are Python code over the table port gives the Databricks host what
it gives `LocalApplication`: its `operations` and its `execution`. The release declares the
operations, the code you run supplies the execution, and the host does not start unless both are
there.

Write the operations into the bundle when you prepare it. `--operations` names the tuple the local
host takes, in an installed module, and the roles file says who may call each:

```sh
uv run python scripts/prepare_databricks_app.py app.bab deployment identities.json \
  postgres:example/app --embedded --data-binding data.json --capabilities capabilities.json \
  --operations approval_desk.operations:DECLARED --operation-roles roles.json \
  --entitlements approval_desk.operations:ENTITLEMENTS --authors user:author@example.com
```

```json
{"list": ["member"], "get": ["member"], "locate": ["member"], "submit": ["member"], "decide": ["reviewer"]}
```

This writes `deployment/application.bab`, a copy of the bundle whose manifest holds `operations`.
Deploy that file; `app.bab` does not change. Preparation prints the copy's path and digest, and
names every operation that nobody may call. The deployment pins the bundle by digest, so an
operator cannot add an operation or a role.

```python
from batten.hosting.databricks.embedded import DatabricksBindings, EmbeddedHost

batten = EmbeddedHost.from_environment(
    Path("deployment/application.bab"), Path("deployment"),
    bindings=DatabricksBindings(execution=ApprovalOperations),
)
```

- **What the execution gets.** The host calls it once as it starts, with the table port and a map
  from each native database role to its person. Everyone uses the App's login, but UMF runs each
  call in the person's own role, so an owner stored in a row is still one of those roles. The map
  holds everyone `tables-migrate` installed. Someone in the roster who was not installed owns no
  row, and their table calls are `unavailable`.
- **Table commands are not operations.** A browser, a GraphQL query or an agent tool that names
  one is refused, whatever roles the person holds. An operation may have the same name as a
  command; the application's code answers it. In an application with its own operations, on the
  local host and on Databricks, no person can call a table command directly: a call is looked up
  among the application's operations, and a table command is not one of them. Tests cover this
  over HTTP on both hosts. An operation id that starts with `tables.` is refused when the
  `LocalApplication` is built or the bundle is read.
- **The table grant.** The table port checks the caller's `tables.<command>` grant. On the local
  host the application lists it in the person's `operations`. On Databricks batten gives every
  table command of an own-operations release to every admitted person, so the operation lookup,
  not the grant, is what keeps a table command from being called directly. A rule that must hold
  whatever application code runs belongs in the model (checks and unique indexes for values and
  single completion, related rules for another row) or behind a batch-listed write.
- **Roles and rows.** The roles decide who may call an operation. What its code then reads or
  writes is decided by UMF's row rules for that person. Table commands have no roles of their own
  here, so the code must not run a command for a person who should not cause it.
- **Time limits.** An operation's `timeout_seconds` may shorten the host's limit of 30 seconds
  (`Limits.timeout_seconds`), not extend it.
- **Which records.** An operation may name a `resource`, and then the bundle needs the
  application's [entitlement settings](entitlements.md) (`--entitlements`; leave it out when no
  operation names one). The host needs token verification, to read a person's groups. Run
  `tables-migrate --grant-batch` once, so the host can read the rows as the batch role. It does
  not start when it cannot read them.
- **Not there yet.** GraphQL selections
  (`selection_kinds` is left out of the bundle). The standalone command line takes no bindings, so
  such an application is embedded.

`batten.hosting.databricks.embedded` also exports `AgentOperator` and `serving_alias`. This ran on
local PostgreSQL 18 only.

### Jobs over UMF tables

Name each operation that may run as a job function with `--job-operation` when you prepare the
release. The manifest then holds `job: true` for it. A job or schedule with any other function is
refused at load, by name. The function also needs a role that the jobs' service principal holds, as
any caller does. A job's `function` is the operation's id as declared, underscores included
([SD-045](../../02-design/solution-designs/SD-045-a-job-function-is-a-declared-operation-id.md)).

Start the run from [your own entry point](jobs.md), with the bindings the App gets, `execution`
included. The function then runs as the application's batch actor, in the same code and with the same
map of people:

- **It reaches tables only from a hook**, through `context.batch_tables()` and the commands you
  [declare there](#access-records-an-application-writes-while-it-runs). Nobody is signed in to a
  job: its process can open no database session as a person, and the table port given to the
  execution refuses every call, whoever the code names.
- **Entitlements do not apply to it.** `job: true` and its role decide, so a function that names a
  `resource` runs without an entitlement row.
- **A retry is safe** when the hook derives each write's key from `call.key`, which is the same for the
  same run key.
- **The secrets.** Besides `BATTEN_LEDGER_KEY`, your `bindings` function must set
  `BATTEN_HOST_MATERIAL`, to the App's value. Neither may be a task parameter.
- **The login.** An installation has one runtime login, so run the jobs as the App's own service
  principal. An operator runs `tables-migrate --login ROLE --grant-batch` for it once.

### Change the tolerated lists later

`toleratedFunctions`, `toleratedGrantees` (the platform's roles) and `toleratedExtensions` say what an
installation accepts of the platform. A migration of its own changes them, and nothing else: the model
and every other setting must stay as installed.

**Change them soon after the platform grants rights on your tables to a role you have not listed.** A host
that is running goes on, but no host starts until the list names that role: a restart, a deployment or a
new instance fails with `head-view-catalog-mismatch`. A new function or extension stops only upgrades.

1. Move every host and tool that uses this database to UMF 0.10.21 first. 0.10.20 refuses a
   database with such a change in its history.
2. See what would change. Give `tables-migrate --plan` the whole new configuration in its `--config`
   file, beside `model`, with the same model as `--previous-model` and a new
   `--migration-id`, one that no earlier migration has:

   ```json
   {"model": "application.umf.json", "configuration": {"schema": "...", "toleratedExtensions": ["vector"]}}
   ```

   It prints the plan's `digest`, the installed `head` and, under `tolerated`, the names each list
   gains and loses.
3. Build the artifact and its table binding from the installed release, as for
   [any upgrade](#upgrade-umf-tables). `configuration.json` holds the whole new configuration, and
   `migration.json` is the file of the last install or upgrade. Give the `--migration-id` of step 2,
   here `002`. `approve-digest` must be the `digest` of step 2.

   ```sh
   batten-databricks tables-prepare BUNDLE DEPLOYMENT --configuration configuration.json \
     --previous-model application.umf.json --previous-migration migration.json --migration-id 002 \
     --prepared-migration migration-002.json --binding binding-002.json
   ```

4. Read the artifact against the database. This changes nothing:

   ```sh
   batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --plan \
     --prepared-migration FILE --artifact-sha256 A
   ```

5. Apply it as any upgrade, with `--approve-digest` and `--expected-head` from step 4.
6. Restart every host. One that was running answers `unavailable` after the change.

A name can be removed only when the platform no longer has what it covered. This is tested on local
PostgreSQL 18. These commands have not run on Lakebase; a rehearsal there made the same change with UMF's own
function.

## Reach an App's MCP server from your own tools

`batten-databricks mcp-bridge --profile P --app NAME` is a stdio server for a person's own MCP client. It
asks the workspace for the App (`databricks apps get NAME --profile P`), then relays each message to
`https://<the App's origin>/mcp` with the person's workspace sign-in (`databricks auth token --profile P`)
and sends nothing else of its own. It needs the `mcp` extra of `novirhyza-batten-local` and the
`databricks` CLI on `PATH`, and it runs in your own environment, in neither locked host profile. The
person signs in first with `databricks auth login --profile P`; the bridge never prompts, opens no
browser and keeps no token on disk. It sets `DATABRICKS_*` to nothing for both CLI calls, so the profile
is the only source of the workspace and the sign-in. An expired token, or a `401` or redirect from the
proxy, is fetched again once; a second refusal answers `sign-in needed: databricks auth login --profile P
(App NAME)`. No redirect is followed. The relay sets a 900-second read timeout and a 300-second write timeout of its own, an implementation choice sized for calls that carry files of up to 12 MiB: SD-046 says the relay sets no timeout and leaves a call timeout to the route's record, so the owner has not yet approved these values.

**Name only an App you would trust with your workspace identity.** The bridge sends your whole workspace
token to the Apps proxy of the App you name, not a token scoped to that App, and an App in the workspace
that is not Batten's, or is owned by someone else, may receive it. At start the bridge prints the App's
name and its creator to stderr; read them.

The App's `/mcp` route is not built, so until it is the bridge reaches no Batten App. What a workspace run
has not shown is listed in SD-046.

## Reference

Every public name of `batten.contracts` and `batten.runtime` is in the [API reference](api-reference.md). The PostgreSQL stores of a deployed host are in [PostgreSQL stores](postgres-services.md).
