<!-- helix:publish audience=developer page=hosting-databricks kind=explanation voice=onboarding budget=2300 reviewed=2026-12-30/evaluator-hosting-2/870a8a9c558e8325 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:feca230e4c1703db -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:ee1218586757a09d -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->
<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->

# Host on Databricks
Run a Batten host as a Databricks App: the identity it runs as, where agents run, and how to reach its MCP server from your own tools.

## On Databricks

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
  `OPTIONS` itself, before the gate, with an empty `204`.
- `batten.serve(app)` installs that layer in front of the whole application. If you run the server
    yourself, give it `batten.front(app)` and not `app`: the host does not open when its lifespan did
    not pass through the front layer.
- Answers are counted in one audit row a minute (`ingress:options`, with `answered`), never one
    row per request. The default is no cross-origin policy.
- The operator may let a browser on another origin read. Set `BATTEN_CORS_ORIGINS` (in the App's
    `app.yaml` environment) to a comma-separated list of exact `https` origins, for example
    `https://reader.example.org`. A wildcard, `http`, `null` or a path stops the host at start.
- The host then answers that origin's preflight for `GET` or `HEAD` itself, still without calling
    your code. It never allows cookies or other credentials, so the call arrives without a signed-in
    person. It has not been run on a workspace.
- **Your own routes** call an operation with
  `await batten.invoke(request, "submit", {...}, key=<a UUID>)`. An action that changes data needs the
  key; the same key again returns the first result.
- They use a declared capability with `async with batten.capabilities(request) as context:`. Both act as
    the person who sent the request and are recorded. A capability context lasts at most the host's
    time limit, 30 seconds by default.
- **`batten.api`** serves `session`, `credentials`, `readiness`, `operations/<operation>` and, when the release
  declares them, `realtime/<channel>` and the agent API at `agent/...`, under the path you mount it
  at. It serves `transfers` when the operator binds it ([move files](hosting-local.md#move-files)).
- **Health.** `/healthz` answers without a person and says only `ok`. Only something inside the
  App can ask it: the Databricks Apps proxy answers that path itself, 200 with no body, whatever
  state the host is in.
- From outside, use `readiness`. It tells a signed-in person whether the
    host can record the next call, and answers 503 when it cannot.
- With UMF tables it also answers 503, with `tables` set to `changed`. That happens when the
    installed tables are no longer the ones the host started with, as after an
    [upgrade](hosting-lakebase-operate.md#upgrade-umf-tables). Restart the App then.
- `/readyz` answers a probe without a person: 200 or 503 with `{"ready": true|false}` and nothing
    else. Ready means open, not draining, the host running, the audit store ready, the tables ready
    or absent, and the identity source ready.
- **Prepare** the deployment with `scripts/prepare_databricks_app.py --embedded`, and name the
  release's authors with `--authors` (or `--no-authors`). It needs no
  renderer files. The stores binding must list `audit`, or the host refuses the deployment.
- **Install** the stores and the tables with the [operator commands](hosting-lakebase.md) before you deploy. The embedded
  host reads the same environment variables and never migrates.
- **Stopping.** `batten.serve` ends Batten's event streams, cancels running agent turns and refuses new requests on SIGTERM.
  A stream of your own must end within 10 seconds. If you run the server yourself, call
  `await batten.drain()` before it waits for open connections.

[`examples/embedded-host`](https://github.com/DocumentDrivenDX/batten/tree/main/examples/embedded-host)
is a small application with its `app.yaml`. It is tested on local PostgreSQL with fabricated
headers. It ran as an App on the dev workspace on 2026-12-15, past one hour and through a restart.

## Act as the signed-in person on Databricks

The host holds the person's forwarded token until it sends the last part of the response or sees
that the client has left. It holds it for at most 15 minutes. It stops 30 seconds before the token says
it expires.

Set `BATTEN_PERSON_TOKEN_SECONDS` (1 to 3600) to change the limit. A background task,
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
dev workspace. It read and wrote a Unity Catalog table as the signed-in person. Adding the scopes
to the App needed no administrator there.

## Run agents on Databricks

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
  Nothing else that the request started keeps it.
- The same limits apply, counted from
    the request: 30 seconds before the token expires, or `BATTEN_PERSON_TOKEN_SECONDS`. A later model
    call or tool is then refused, and the person sends another message to go on.
- **A session about one resource.** In an embedded host, start it from your own route:
  `await batten.start_session(request, "<agent>", {"workspace": [workspace_id]})`. Resolve the id
  from your data first. Your `AgentOperator(authorize=...)` hook then gets `session_id` and `held`
  at every gate, and must return true only while the person may still use what the session holds.
- A browser cannot set this, and a session it creates itself holds nothing, so refuse an empty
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
workspace with:

- two Apps on one Lakebase database
- a Claude serving endpoint called as the signed-in person
- a streamed turn that called a tool
- a follow that lasted past the proxy's limit

One person took part.

## In general

Batten closes owned resources in reverse dependency order. It leaves borrowed services open. Incomplete cleanup remains visible instead of reporting a completed shutdown.

## Let an agent take longer turns

Tether reads a turn's result from its stored entries. It reads at most `max_lookup_entries` of them (2,000
unless you set it) and at most `client_limits.max_read_bytes` in all (1 MiB unless you set it).
Under these defaults the bytes end it first, near 1,800 entries of the size below, so a turn of
fewer than 2,000 entries may already be too long. The default `max_steps` with one tool call in
each step fits both.

A turn past either limit does its work, but the API answers 500 when its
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

## Reach an App's MCP server from your own tools

`batten-databricks mcp-bridge --profile P --app NAME` is a stdio server for a person's own MCP client. It
asks the workspace for the App (`databricks apps get NAME --profile P`). It then relays each message to
`https://<the App's origin>/mcp` with the person's workspace sign-in (`databricks auth token --profile P`)
and sends nothing else of its own. It needs the `mcp` extra of `novirhyza-batten-local` and the
`databricks` CLI on `PATH`, and it runs in your own environment, in neither locked host profile.

The person signs in first with `databricks auth login --profile P`; the bridge never prompts, opens no
browser and keeps no token on disk. It sets `DATABRICKS_*` to nothing for both CLI calls, so the profile
is the only source of the workspace and the sign-in. An expired token, or a `401` or redirect from the
proxy, is fetched again once; a second refusal answers `sign-in needed: databricks auth login --profile P
(App NAME)`. No redirect is followed.

The relay sets a 900-second read timeout and a 300-second write timeout of its own. This is an implementation choice sized for calls that carry files of up to 12 MiB. SD-046 says the relay sets no timeout and leaves a call timeout to the route's record, so the owner has not yet approved these values.

**Name only an App you would trust with your workspace identity.** The bridge sends your whole workspace
token to the Apps proxy of the App you name, not a token scoped to that App. An App in the workspace
that is not Batten's, or is owned by someone else, may receive it. At start the bridge prints the App's
name and its creator to stderr; read them.

The App's `/mcp` route is not built, so until it is the bridge reaches no Batten App. What a workspace run
has not shown is listed in SD-046.
