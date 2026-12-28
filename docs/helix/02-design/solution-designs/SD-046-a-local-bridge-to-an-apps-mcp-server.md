---
ddx:
  id: SD-046
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-039
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: ADR-024
      kind: informed_by
    - id: ADR-025
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: ADR-027
      kind: informed_by
    - id: SD-047
      kind: informed_by
---

# SD-046: A local bridge from a person's own tools to a deployed App's MCP server

**Status**: Accepted by the owner on 2026-12-28 (item 176). The bridge is not built. The owner answered yes
to each of the four questions of section 8: A (the App's name and creator are printed at start, and the
guide warns), B (the bridge command may run outside both locked environments, in the person's own; one
sentence is added to ADR-025), C (the shim reads a settings file and answers a second call) and D (a bridge
for a host outside Databricks is a later record). On 2026-12-25 the owner decided that Batten builds the bridge for every Batten application, rather than one
application building its own. This record says what the bridge is, what it trusts, how it is checked
without a workspace, and the order it is built in. It reads Batten at `e99fe523` (main). Pull requests
[#302](https://github.com/DocumentDrivenDX/batten/pull/302) (the `mcp` extra and local MCP),
[#309](https://github.com/DocumentDrivenDX/batten/pull/309) (ADR-027) and
[#305](https://github.com/DocumentDrivenDX/batten/pull/305) (the SD-039 record, a held proposal that nothing here builds on) are merged. The local stand-ins plan
for the Databricks workspace is not in this checkout, so its slice names (S1, P2, P4, T1, P7) are as the
earlier draft of this record gave them and are not checked here.

**In one sentence:** the App's `/mcp` route is neither built nor designed, it is the next record (section
6), and until it exists the bridge reaches nothing.

**Scope and stated limits.** The bridge serves only a person who has a Databricks workspace CLI sign-in on
their own machine (`databricks auth login`). A person who reaches the application through another identity
is not covered. Unattended use, such as scheduled authoring with no person present, is not covered either:
there is no person to hold a CLI sign-in, and a job's credential is its run-as identity, not a person.

## 1. The question

A person works with a coding assistant, or another MCP client, on their own laptop. The application they
work in is deployed as a Databricks App that serves its declared operations as MCP tools
([CONTRACT-039](../contracts/CONTRACT-039-mcp-server.md)). The client must reach that server as that
person, never under a shared identity, and no application may carry sign-in or token code of its own.

CONTRACT-039 names the answer and leaves it out of its scope: "Sign-in belongs to the host; a client that
cannot sign in uses a local bridge that holds the person's token." This record designs that bridge.

The first application to need it is an authoring application, in its Databricks slice. Its first tools
are five read tools, and its requests and results reach 12 MiB, because some tools carry files. Until the
route exists, its authors work over stdio on the local host. It does not need the Databricks `/mcp` route
any sooner than the order of section 7 gives.

## 2. What exists

| Piece | State | What the bridge needs from it |
| --- | --- | --- |
| `batten.mcp`, wheel `novirhyza-batten-mcp` (CONTRACT-039 slice 1) | On main: the catalog, the call path, `serve_stdio`, and `McpHttp` (stateless streamable HTTP, JSON only, revision 2026-07-28), on the official SDK `mcp` 2.4.0 | Both ends of the relay, from the same SDK |
| `batten run BUNDLE --mcp-catalog FILE` and the `mcp` extra of `novirhyza-batten-local` (#302) | On main. The extra is `mcp = ["novirhyza-batten-mcp==0.1.0a6"]` in `packages/batten-local/pyproject.toml`, and no host lock holds it. Without it the command prints the install hint (`hosting/local/_mcp.py`) | The extra the bridge ships behind (3.5). The local host needs no bridge: its stdio server is already the command the client runs |
| ADR-027 and the `databricks-apps-mcp` profile (#309) | Accepted, on main. This profile installs the `mcp` SDK on an App on purpose | An App that serves MCP is prepared under that profile. The bridge adds nothing to it, and 3.5 says what that means for where the bridge can run |
| The `/mcp` route of the Databricks host | Not built, and no record designs it yet (CONTRACT-039, "Not built"; `ROADMAP.md`, "MCP served by the hosts") | The App end of the relay. Section 6 lists what its record must decide |
| The Databricks gate (`hosting/databricks/_gate.py`, `_platforms.py`, `identity.py`, SD-022) | On main. The Apps proxy signs the person in and forwards `X-Forwarded-Email`, `-User`, `-Host`, and, with user authorization, `-Access-Token`. The gate checks the host name, and the `Origin` on every method but `GET` and `HEAD`. It resolves the person from the headers and in `token` mode reads SCIM `Me` (`WorkspaceMe`) with the person's own token. For the Apps platform it removes one header before the application sees the request: `x-forwarded-access-token` (`strip=apps_private_header`). Other forwarded headers reach the application as the proxy sent them. It refuses with `403 {"status": "denied", "code": "denied"}` | Nothing changes. It is the only verifier the bridge relies on |
| `hosting/databricks/_signin.py` | On main. One function, `cli_token(profile)`, which `_platform_cli.py` uses (`rest_over_cli`). It runs `databricks auth token --profile P --output json` through `_bundle.run_cli` and returns only `access_token`. So it has **no expiry**, it passes the **whole environment** to the child (no `DATABRICKS_*` cleaning), it fails with the fixed text "databricks CLI failed" after a 900-second timeout, and it has no `apps get` | The person's token, through this one helper. Slice 1a changes it (3.1, section 7) |
| `batten.testing.FakeWorkspace`, `_scim.py` and the `databricks` shim (`batten/testing/_shim.py`) | On main. The fake answers the person's read (`Me`) and signs a **service principal** in (client credentials); it has no sign-in for a person. The shim answers `auth token` only, signs in at the fake with a **client-credentials** grant, prints `expires_in` rather than `expiry`, and reads `DATABRICKS_HOST`, `DATABRICKS_CLIENT_ID`, `DATABRICKS_CLIENT_SECRET` and `SSL_CERT_FILE` from its environment | The bridge's local tests (section 4). The shim changes, as 3.1 and section 4 say |
| `batten.testing.apps` (the Apps proxy) and an apps route of the fake | Not built | Slice 1a adds the route and the proxy's bearer path (section 4) |
| The container host (SD-038, a proposal) and a host without Databricks (SD-047, accepted 2026-12-25) | Nothing is built. SD-047 decides the host without Databricks and how its people sign in | Nothing yet (3.4) |

## 3. The design

### 3.1 What the bridge is

**A relay from stdio to HTTP that adds the person's own workspace sign-in to each request.** It is one
subcommand:

```text
batten-databricks mcp-bridge --profile <cli-profile> --app <app-name>
```

The person's MCP client starts it as a local stdio server, the same way it starts `batten run ...
--mcp-catalog` against the local host. So the client sees one shape on every host: a command on stdio.
A non-interactive program that the signed-in person runs on their own machine may start it as its stdio
child in the same way. That is not unattended use: the person's CLI sign-in must exist, and nothing here
covers a run with no person. The bridge never prompts and never opens a browser. If the sign-in is missing, it answers with
an error and exits.

- **Client side: stdio.** The SDK's stdio server transport, on the process's stdin and stdout. Nothing
  else writes to stdout. Messages for the person go to stderr.
- **App side: streamable HTTP, stateless, JSON only.** The SDK's streamable HTTP client transport, one
  `POST` per message to `https://<app-origin>/mcp`, revision 2026-07-28, as `McpHttp` serves it. There is
  no `GET`, no stream and no session id.
- **It moves raw messages between the two transports.** It builds no `ClientSession` and no `Server`,
  which would initialize again and rewrite what they carry. So the client's `clientInfo`, its `_meta` and
  its `batten/idempotency-key` reach the App unchanged. The App's audit names the person's own client,
  and CONTRACT-039's key rules hold as they do for a client that speaks HTTP directly. The bridge does not
  hold the catalog, list tools, check permissions, choose keys or rewrite results.
- **It sets no limit below the server's.** It applies no body size limit and no read timeout of its own;
  the route's body limit and result limit govern, and so would a call timeout, which is new work for the
  route's record (section 6, item 8): `McpHttp` has `max_body_bytes` and `McpServer` has
  `max_result_bytes`, and neither has a call timeout today. Only connecting has a timeout, 30 seconds.
- **Where it runs.** On the person's own laptop, started by the person or by a program the person runs,
  for the client they chose. One person per process, like `serve_stdio`.

**Its own HTTP client.** `relay_stdio` gives the SDK transport an HTTP client it builds itself:

- Redirects are off in the client the relay builds. **Unverified:** that the SDK 2.4.0 transport ignores
  the client's redirect setting and follows only a 307 or 308 that stays on the endpoint's origin. The lock
  has `mcp` 2.4.0 depending on `httpx2`, but this record did not read the transport's code or run it. The
  retry rule below is written so that it does not depend on the answer: it handles every redirect itself,
  and the test of section 4 (number 4) is what shows that no redirect is followed. Until that test passes,
  the claim is not shown.
- An authentication flow adds these headers to each request as it is sent, not once at start:

  | Header | Value |
  | --- | --- |
  | `Authorization` | `Bearer <token>` |
  | `Origin` | the App's origin, as resolved at start; the same value the route's `origins` list holds (section 6, item 4) |
  | `User-Agent` | `batten-mcp-bridge/<version>`, so the gate's ingress refusals and the App's logs can tell the bridge from a browser |

- Proxy variables and `.netrc` are not used. Certificates are checked with Python's default context,
  which reads `SSL_CERT_FILE` as `WorkspaceMe` does. A laptop that can reach the workspace only through an
  HTTP proxy is not supported by the first slice.

**One retry rule.** If the proxy answers `401`, or any `3xx`, the flow fetches the token again, once, and
sends the same request once more. This is safe because the proxy answered, so the App never saw the
request. If the second answer is again `401` or `3xx`, the bridge answers the client's request with
`sign-in needed: databricks auth login --profile <cli-profile> (App <app-name>)`, and follows nothing.
Before each request, the flow also fetches a new token if the one it holds expires within 60 seconds,
going by the `expiry` the CLI reported.

**Every other answer that is not a success** becomes a JSON-RPC error with the request's id. A JSON-RPC
error body from the server passes through as it is. Anything else (the gate's `403` with its
`{status, code}`, a proxy error page, a `413` or a `5xx`) is turned into a JSON-RPC error that carries the
HTTP status and, when the body has one, the gate's `code`. A wrapper around the client's transport does
this, so the SDK passes the error on under the request's id instead of its generic "Server returned an
error response".

**The App's origin comes from the workspace, once.** At start the bridge asks the workspace for the App:
`databricks apps get <app-name> --profile <cli-profile> --output json`, through the same helper. It
reduces the `url` it gets back to an origin: `https`, a host, and an optional port under the same grammar
as the workspace host (the stand-ins plan's slice T1: a port from 1 to 65535). Userinfo, a path, a query or
a fragment are refused. It resolves the origin once and never again while it runs. A `404` from the App
later, or an origin that no longer answers, is an error telling the person to restart the bridge.

**The CLI child sees only the profile.** Both CLI calls (`auth token` and `apps get`) run through
`_signin.py`, which removes every `DATABRICKS_*` variable from the child's environment. A stray
`DATABRICKS_HOST`, `DATABRICKS_TOKEN` or `DATABRICKS_CONFIG_FILE` in the person's shell, or in the MCP
client's `env` block, therefore cannot make the two calls resolve different workspaces. The profile is the
only source. The bridge does not read `DATABRICKS_TOKEN` or the SDK's ambient credentials itself: a job's or
a notebook's credential is its run-as identity, not the person (the approver plan's rule).

What `_signin.py` has today, and what slice 1a changes in it: it has `cli_token(profile)` only, returning
`access_token` alone, through `_bundle.run_cli`, which passes the whole environment. Slice 1a makes the
helper return the token **and its `expiry`** (the 60-second early refresh needs it; a reply without an
`expiry` is refetched only on a `401` or a redirect), removes `DATABRICKS_*` from the child's environment,
takes a timeout (the bridge passes 30 seconds, `platform` keeps its 900), and adds `apps get`. Its error
text stays free of the token and names the failed command. The cleaning reaches the `platform` commands
too, because `rest_over_cli` calls `cli_token`. **That is a behaviour change for them:** an operator who
today signs `platform` in through `DATABRICKS_HOST` or `DATABRICKS_CONFIG_FILE` in the shell, with a profile
that does not carry them, would stop being able to. Slice 1a therefore carries its own test for `platform`
(with a stray `DATABRICKS_HOST` in the environment, the CLI child is run without it), and the guide for
`platform` says that the profile is the only source. The other users of `run_cli` (bundle commands) are not
touched.

**What it stores on the laptop: nothing.** The sign-in stays where the workspace CLI keeps it, in the
CLI's own token cache, refreshed by the CLI. The bridge keeps the access token in memory only. It writes
no file, no keychain entry and no environment variable. The token never appears on stderr, in a JSON-RPC
error, in an argument list or in a child's environment.

**Why `Origin`.** The gate refuses a `POST` unless its `Origin` is exactly the App's own origin, and MCP
clients send none (CONTRACT-039, trust). The check proves that a request comes from the App's own page,
which stops another page in a browser from driving the App with the person's cookies. A program outside a
browser that names its own target's origin claims nothing false, and opens nothing the check guards. The
bridge never sends `OPTIONS`, so SD-041 does not change this.

The route has a second check on the same header. `McpHttp` builds the SDK's
`TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_origins=list(origins))`, and with
its default empty `origins` it refuses any request that carries an `Origin` with `403` (CONTRACT-039). The
bridge always sends the App's origin, so the route must put that origin in `origins`. This is the existing
rule, not a new one: the route takes one value, the App's own origin, and gives it to the gate and to
`McpHttp`. Section 6 item 4 makes the route's record say how it gets that value.

### 3.2 The identity, and what the bridge trusts

On the Databricks App, the person is whoever the Apps proxy signed in from the bearer token. The gate
resolves them as it resolves a browser request: the forwarded headers, the host name check, the `Origin`
check, and in `token` mode `WorkspaceMe` with the forwarded token. Then come admission (roster, groups,
invitations; SD-022 and SD-034), roles, and the host's permission check on each call.

- **No second verifier.** The bridge verifies nothing, and the App adds nothing for it.
- **No second token path inside Batten.** The application sees the person only through the forwarded
  headers, as today. For the Apps platform the gate drops `x-forwarded-access-token` and nothing else
  (`strip=apps_private_header`), and the route drops `Authorization` beside it (section 6).
- **No way in that the gate does not check.** The bridge listens on no port and sends no forwarded header,
  so the bridge itself cannot forge one. Whether a forwarded header sent by some other client reaches the
  App as sent depends on the Apps proxy overwriting it. **That is unproven:** the gate strips one header, not
  the others, and no workspace run has shown the proxy's behaviour. The stand-in proxy overwrites them by
  construction, so a local test of it proves nothing about the real proxy. It is listed in section 4 as
  not shown.
- **The audit is unchanged.** Each frame says `via: mcp`, the client's own name, and the person.

**What the person trusts, stated plainly.** The bridge sends the person's full workspace token to the Apps
proxy of the App they name. That token is the CLI's sign-in, with the person's whole workspace identity.
It is not the narrower `X-Forwarded-Access-Token` the proxy makes for one App. `--app` accepts any App in
the workspace, including Apps that are not Batten's and Apps that other people own. If the proxy passes
`Authorization` on to the App's code, that App holds the person's workspace identity for the token's
lifetime. The `/mcp` route's stripping protects only Batten Apps. Whether the proxy passes the header on
is not known until a workspace run shows it (section 4), and the design does not depend on that answer.
So the guide says: name only an App you would trust with your workspace identity. At start the bridge also
prints the App's name and its creator to stderr, both taken from the same `apps get` call, so the person
sees whose App they are signing in to. (The creator's field name in `apps get` is not shown until a
workspace run.) The `sign-in needed` message names the App as well. Whether to accept this is owner
question A.

### 3.3 Alternatives rejected

| Alternative | Why not |
| --- | --- |
| The client speaks streamable HTTP to the App itself, with a fixed bearer header | The token expires in about an hour, the client would have to send the App's `Origin`, and each client would hold the token in its own settings file |
| A general-purpose stdio-to-HTTP proxy from a third party, with a command that supplies the header | It may follow redirects and log headers, and it is a dependency outside every lock and every review |
| A listener on loopback HTTP | Pages in the person's browser and other users of the same machine can reach a port. Stdio has no listener |
| MCP's own authorization (OAuth protected-resource metadata) on the App | CONTRACT-039 excludes it: sign-in belongs to the host |
| Letting the gate pass a `POST` without `Origin` on `/mcp` | A second rule in the gate, for a check the bridge can already satisfy honestly |

### 3.4 A host without Databricks: a later record

A host without Databricks has its own sign-in, which [SD-047](SD-047-a-host-without-databricks.md)
(accepted 2026-12-25) decides. A program outside a browser has no way to hold a browser session, so
reaching such a host needs its own door, and that door belongs to the record that follows SD-047's sign-in
once it is built. **It is not designed here, and nothing in this record builds on SD-038, SD-039 or SD-040,
which are held proposals (SD-047 keeps them so).** The authoring application's first release does not need it. Whether this
waits for a later record is owner question D.

### 3.5 Where it ships, and which profile it runs under

- **The relay** is portable: `relay_stdio(url, headers, refresh)` in `batten.mcp`. `headers()` returns
  the headers for the next request, and `refresh()` fetches a token again under the retry rule. It stays
  public and joins `scripts/public-api.json`, because the boundary check refuses an import of a private
  module from another package, and its caller is in `novirhyza-batten-local`. Its HTTP client is the
  SDK's own (`httpx2`, installed with `mcp`), so `httpx2` joins `batten.mcp`'s vendor list in
  `scripts/boundary_model.py`. `boundary_model.py` allows only `mcp`, `mcp_types` and `starlette` for that module today, so the `httpx2`
  addition is needed.
- **The Databricks sign-in part** is the existing `hosting/databricks/_signin.py` in
  `novirhyza-batten-local`, changed as 3.1 says (expiry, cleaned environment, timeout, `apps get`). One
  helper serves every command that needs the person's own workspace token.
- **The command** is `mcp-bridge` in the `batten-databricks` script of `novirhyza-batten-local`, behind
  the `mcp` extra that #302 added. It ships in that extra rather than in a wheel of its own: a person who
  authors locally has already installed the extra for `batten run --mcp-catalog`, and a separate wheel
  would be a second package for one command. Without the extra, the command says which extra to install,
  as `batten run --mcp-catalog` does.

**It is a person's tool, outside both locked profiles.** ADR-025 decision 4 assigns every entry point of
`batten.hosting.databricks` that it lists to `databricks-apps` or `databricks-operator`, and says that
each entry point names its own profile. `mcp-bridge` is a third kind of entry point:

- it names no profile, admits no documents, reaches no database and decides nothing;
- it acts only through the App's gate, as the person, so nothing it does is an operator's decision;
- it runs in the person's own environment, which no lock checks, with `novirhyza-batten-local[mcp]` and
  the `databricks` CLI on `PATH`, like `batten run --mcp-catalog`;
- decision 5 keeps the `batten-databricks` script "for the local and development environments, where no
  lock is checked".

**Nothing makes it refuse inside an App.** In a `databricks-apps` or `databricks-operator` environment the
`mcp` extra is absent, so `mcp-bridge` prints the install hint. In a `databricks-apps-mcp` environment
(ADR-027) the SDK is installed on purpose, the bridge's imports succeed, and nothing refuses it by name. It
would then fail at sign-in, because an App has no `databricks` CLI profile for a person. That is harmless:
the command is not in an App's start path, which ADR-024's admission governs, and it holds no authority an
App lacks. A refusal by name in a locked environment would be a new rule, and this record does not ask for
one. The entry point that would own it is `mcp-bridge`'s own module, which names no profile.

ADR-025's text did not settle this. Its sentence "each entry point names its own" reads as covering every
entry point of the module, and `mcp-bridge` is the first that names none. The owner answered yes to owner
question B, and approved one sentence in decision 4 of ADR-025, which says that the local bridge command
names no profile and may run in a person's own environment. Nothing else in ADR-025 changed.

**No lock moves.** The `databricks-apps`, `databricks-apps-mcp`, `databricks-operator` and `local` locks,
their install files and their digests stay the same. No dependency is added: the SDK and its HTTP client
are already in the extra, and the `databricks` CLI is an executable outside the Python environment, as it
is for `platform`.

### 3.6 What an application declares

Nothing for the bridge. An application that serves MCP on a Databricks App does what #302, #309 and the
`/mcp` route define. It declares its `batten.mcp` catalog, and its deployment is prepared under
`databricks-apps-mcp`. An application that builds its own app around `EmbeddedHost` mounts the route with
its own body and result limits (section 6). A person can reach the App from their own tools once the
operator has admitted them, through the same roster, groups or invitations as in the browser. The bridge
asks for no user authorization scopes of its own.

A client that speaks HTTP itself, sends a session header, asks for an event stream and sends no `Origin`
is refused by a stateless, JSON-only route behind the gate. Such a client reaches the App through the
bridge instead.

## 4. How it is checked on this machine

The owner's rule: test locally with stubs and local processes behind identical interfaces, and serve
yourself. No slice of this record needs a workspace sign-in to be verified. The bridge uses the one
stand-in of the local stand-ins plan and adds to it. It does not build a second one.

| Stand-in | What the bridge uses or adds | State |
| --- | --- | --- |
| `batten.testing.FakeWorkspace`, the HTTPS server, with its `trustme` CA and `ws.env()` | Tokens with expiries on the fake's clock, issued to a service principal that stands in for a person, `Me` over HTTPS for `token` mode, and a `GET /api/2.0/apps/{name}` answer (an apps route module) giving the App's `url` as `https://127.0.0.1:<port>` | The fake is on main; the apps route is added by slice 1a |
| The `databricks` shim (`batten/testing/_shim.py`) | **It changes.** Today it reads `DATABRICKS_HOST`, `DATABRICKS_CLIENT_ID`, `DATABRICKS_CLIENT_SECRET` and `SSL_CERT_FILE` from its environment, which the cleaned child environment of 3.1 removes, so the shim could not run. `write_shim` instead writes a small JSON file next to the shim with the fake's address, the client id and secret, and the CA path, and the shim reads that file. It keeps the client-credentials grant it has (the fake signs a service principal in this way and offers no refresh-token grant for a person today, so the token the bridge's tests use stands in for a person's, and the tests say so; whether the real CLI's token differs is for a workspace run). It prints `expiry` (an RFC 3339 time computed from the fake's `expires_in`) beside `access_token`. **A second call, `apps get NAME --profile P --output json`, answered by calling the fake's real apps route over TLS.** The shim also records its own arguments and environment to a file, so tests can inspect them. **Which field the real CLI prints for the expiry is not checked** (this record and the shim assume `expiry`); a run on a workspace shows it | On main with one call. The file, `expiry`, the second call and the record are slice 1a; the second call needs owner question C, decided together with this change |
| `batten.testing.apps`, the one Apps proxy | **A bearer path:** a token the fake issued becomes `x-forwarded-email`, `-user`, `-host` and `-access-token`; any other or expired token gets a `401`, or a redirect to a sign-in page (the test chooses which); `Authorization` is removed; forwarded headers sent by the caller are overwritten. The proxy wraps any ASGI app. Its overwriting is by construction, so no test of it shows what the real proxy does | Not built. Slice 1a |
| The App | In slice 1a, an `McpHttp` with a fabricated catalog, with `origins` holding the stand-in's origin, and whose `person` reads the forwarded email the proxy set. In slice 1b, the real Databricks host with its `/mcp` route, on PostgreSQL from pgserver | 1b, in process around `batten.testing.embedded_host` |
| The client | The official SDK's `mcp.Client` over stdio, to a `batten-databricks mcp-bridge` child process with `ws.env()` | none |

`WorkspaceMe` reaches the fake over HTTPS through `DATABRICKS_HOST` and `SSL_CERT_FILE` in the test
process, which is not the CLI child: the cleaning applies to the child only. Nothing here uses the
`scheme=` parameter the stand-ins plan's slice P7 removes. The bridge's origin check accepts the
stand-in's `127.0.0.1:<port>` under the T1 grammar.

What the tests show:

1. A person lists tools and calls one through the bridge, and each frame names that person, `via: mcp` and
   the client's own name. A second token is a second person. (1b)
2. A change with a client key is applied once, even when the client retries through the bridge. (1b)
3. Each refusal ends in its stated error: signed out, a failed refresh, an unknown App, an origin with a
   path or userinfo, a later `404` from the App, the gate's `403` (carrying its status and code), a `413`,
   and an answer that is not JSON. (1a; the gate's `403` in 1b)
4. An expired token is fetched again, once, and the call succeeds. This holds whether the proxy answers
   the expired token with `401` or with a redirect. A second failure ends in `sign-in needed`, and no
   redirect is followed, including a 307 or 308 to the App's own origin. This test is also what shows the
   SDK's redirect behaviour of 3.1. (1a)
5. `Authorization` and `x-forwarded-access-token` never reach the application. (1b, through the gate.) A
   forwarded header sent from the client side is overwritten by the stand-in proxy, which shows only that
   the stand-in does it. It says nothing about the real proxy.
6. The bridge writes nothing under a temporary `HOME`. The shim's record shows that no `DATABRICKS_*`
   variable reached either CLI call, with stray `DATABRICKS_HOST` and `DATABRICKS_TOKEN` set in the
   bridge's own environment. The same test runs `platform`'s token call. The token never appears on stderr, in any JSON-RPC error, in any
   argument list or in any child's environment. (1a)
7. A 12 MiB request and a 12 MiB result pass through the relay unchanged. (1a, against `McpHttp` with
   limits set above that)
8. On every change, without PostgreSQL: `relay_stdio` against `McpHttp` in process, behind the proxy,
   with the shim. (1a)

**What only a real workspace can show.** These points stay recorded as not shown. A later run on the
development workspace confirms them when a sign-in exists. That run gates nothing, and nothing waits for
it:

- that the Apps proxy accepts the CLI's token as `Authorization: Bearer` on a `POST` to an App;
- what `X-Forwarded-Access-Token` holds for such a request, and that `WorkspaceMe` accepts it;
- whether the proxy passes `Authorization` on to the App (until this is shown, the guide gives the
  warning of 3.2);
- whether the Apps proxy overwrites a forwarded header that a client sends, since the gate strips only
  `x-forwarded-access-token`;
- how the SDK 2.4.0 transport treats redirects, if test 4 has not shown it by then;
- the field the real CLI prints for the token's expiry (`expiry` is assumed);
- the field of `apps get` that names the App's creator;
- that a `POST` carrying the App's own `Origin` passes the proxy;
- whether the proxy answers a missing or expired token with `401` or a redirect (the bridge handles
  both);
- the `Host` value the App receives behind the proxy;
- the `url` field of `apps get`, and the lifetime of the CLI's token.

## 5. Risks

- **The token on the laptop.** It is the person's own, kept by the CLI as it is for every CLI command. The
  bridge holds a copy in memory for as long as it runs. Anyone who can write to the bridge's stdin acts as
  the person, as with `serve_stdio`, so the person or their own program starts it.
- **The token at the App.** This is the trust of 3.2, and owner question A.
- **Prompt injection through results.** This is CONTRACT-039's risk, unchanged: the bridge relays what the
  App answers.
- **Who is not covered.** A person with no CLI sign-in on their machine, a person who reaches the
  application through another identity, and unattended runs (see the scope at the top).
- **A token sent somewhere else.** The origin comes from the workspace the profile names, once. It must be
  `https`, with no path or userinfo, and nothing follows a redirect.

## 6. What the `/mcp` route's record must decide

Without the route, the bridge reaches nothing. So SD-046 designs the relay completely, but not yet the
whole feature. The route's record (the next CONTRACT-039 slice) is to be written with the bridge in view,
and must decide:

1. **How it is mounted.** `McpHttp` behind `RequestGate`, from the release's declaration (CONTRACT-039
   open question 1, the host serving it). `person` is `request.state.actor`, and `invoke` comes from the
   host.
2. **How an embedding application gets it.** An application that builds its own app around
   `EmbeddedHost` mounts or receives `/mcp` with its own `max_body_bytes` and `max_result_bytes`. The
   authoring application needs 12 MiB for each.
3. **`hosts`.** It must be the `Host` value the App actually receives behind the proxy, which may be an
   internal address rather than the public name. Only a workspace shows which, so the record says how the
   value is configured, not guessed.
4. **One value for `Origin`.** The gate checks the App's own origin, and `McpHttp`'s `origins` is the SDK's
   check on the same header, which refuses any `Origin` when the list is empty. The route passes `origins`
   the App's own origin, derived from the same value the gate uses, so that the bridge's requests pass both.
   The record says where that value comes from.
5. **`Authorization` is dropped beside `X-Forwarded-Access-Token`,** in the gate's `kept`.
6. **A gate refusal reaches an MCP client as an error it can read.** The bridge maps the gate's `403`
   either way (3.1). The route's record says whether the gate answers JSON-RPC on `/mcp` itself.
7. **`GET /mcp` answers `405`.**
8. **The body limit, the result limit and the call timeout,** with their defaults and how a deployment
   raises them. The first two exist (`max_body_bytes` on `McpHttp`, `max_result_bytes` on `McpServer`). A
   call timeout does not exist in either today, so the route's record must add one, sized for long calls
   that carry files of up to 12 MiB, and must say how a deployment raises it.
9. **The `databricks-apps-mcp` lock (ADR-027) holds `mcp`,** so an App prepared under it starts. This is on
   main already.

## 7. Slices

What has merged, and what has not:

| | Item | State |
| --- | --- | --- |
| R1 | #302: local MCP over stdio, and the `mcp` extra | Merged |
| R2 | #309: ADR-027 and the `databricks-apps-mcp` profile | Merged |
| R3 | The `/mcp` route: its record (section 6) and its build | Not designed. Medium |
| R4 | `_signin.py` | Exists, with one function and no expiry or cleaning. Slice 1a changes it (3.1) |
| R5 | The fake workspace and the shim | On main in the forms of section 4. The apps route, the shim's file, `expiry` and second call, and the proxy are slice 1a |

`relay_stdio` in `batten.mcp` depends on none of these.

This record's slices:

| Slice | Content | Size | Needs |
| --- | --- | --- | --- |
| 1a | `relay_stdio` and its HTTP client in `batten.mcp`; the expiry, cleaned environment, timeout and `apps get` in `_signin.py`, with the test for `platform`; `batten-databricks mcp-bridge`; the fake's `apps` route, the shim's file, `expiry`, second call and record, and the proxy's bearer path; tests 3, 4, 6, 7 and 8 against `McpHttp` in process behind the proxy | Medium: about 300 lines of code and 400 of tests, two to three days | Nothing unmerged |
| 1b | Tests 1, 2, 3 (the gate's `403`) and 5 against the host's `/mcp` route behind the proxy, on pgserver; CONTRACT-039 "Not built" and ROADMAP lines; a guide section on setting up a client, with the warning of 3.2 | Small: about one day | 1a, R3 |
| Later | A bridge for a host without Databricks (3.4), in its own record | Not estimated | SD-047's sign-in built |

A run on the development workspace, when a sign-in exists, confirms the points listed in section 4 and
corrects the record and the guide to match what it showed. It is not a slice, and nothing waits for it.

## 8. Questions for the owner

The owner answered yes to all four on 2026-12-28 (item 176); the answers are in the status line. The
questions and their options are kept as asked.

**A. The token the App receives.** The bridge sends your full workspace sign-in token, not a token scoped
to one App, to the Apps proxy of whichever App you name. That includes Apps that other people own. Do you
accept that, with the App's name and creator printed at start, and a plain warning in the guide?
- If yes: the bridge prints the App's name and creator to stderr at start, taken from the same `apps get`
  call, and the guide tells people to name only an App they would trust with their workspace identity.
- If no: the bridge would need a token scoped to one App, which the CLI cannot make today, so the bridge
  waits until it can.
- Recommendation: yes, with the name and creator printed. A warning in a guide alone is
  not enough. The route's dropping `Authorization` is a promise about a route that is not built, so it is
  not a reason.

**B. Running outside both locked profiles.** ADR-025 decision 4 says that each entry point of
`python -m batten.hosting.databricks` names its own profile, and `mcp-bridge` would name none. May
`batten-databricks mcp-bridge` run outside both locked profiles, in a person's own environment, because it
decides nothing and acts only through the App's gate? Nothing stops it from starting inside an App built
under `databricks-apps-mcp`, where the SDK is installed on purpose. It would fail at sign-in there, and it
holds no authority the App lacks.
- If yes: one sentence is added to ADR-025 decision 4, as an edit you approve, saying that a person's tool
  which admits no documents, reaches no database and decides nothing names no profile. No lock changes.
- If no: the bridge needs a third locked profile for a person's tool, which is a new lock to resolve and
  approve, or it moves out of `batten.hosting.databricks`.
- Recommendation: yes, now that the claim that an App refuses it is gone. Decision 5
  already keeps the script for environments where no lock is checked.

**C. A second call in the test shim, and the shim's change.** The `databricks` shim in `batten.testing`
answers one call, `auth token`, on purpose, so that it cannot grow into a fake of the CLI. It also needs
`DATABRICKS_*` variables that the bridge's cleaned environment removes. May the shim read the fake's address
and credentials from a file beside it, and answer a second call, `apps get`, by calling the fake workspace's
real apps route?
- If yes: a few lines in the shim. The one-call rule becomes a two-call rule, changed in the same pull
  request, and the bridge's tests use the same path as the bridge.
- If no: the bridge reads the App over REST with the person's token. It then needs the workspace host from
  a third CLI call (`auth env`) or from a second reader of `~/.databrickscfg`, which is more code in the
  product rather than in the test stand-in, and the shim still needs the file.
- Recommendation: yes. It is decided together with the shim change.

**D. A host without Databricks.** Is the bridge for a host without Databricks a later record, written
after the sign-in that [SD-047](SD-047-a-host-without-databricks.md) decides is built?
- If yes: nothing more now. This record covers the Databricks App only, and the authoring application's
  first release needs nothing more.
- If no: this record grows a new door in that sign-in, designed before it exists.
- Recommendation: yes. SD-047 now decides how a host without Databricks signs people in.
