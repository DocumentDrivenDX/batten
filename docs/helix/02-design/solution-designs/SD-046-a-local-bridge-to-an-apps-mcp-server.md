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
---

# SD-046: A local bridge from a person's own tools to a deployed App's MCP server

**Status**: Proposed. Nothing is built. The owner decided on 2026-12-25 that Batten builds the bridge for
every Batten application, not one application for itself. This record says what it is, how it is
checked without a workspace, and in what order it is built. Batten is read at `f7f2ad86`, with pull
request [#302](https://github.com/DocumentDrivenDX/batten/pull/302) at `2952eee1` and draft
[#309](https://github.com/DocumentDrivenDX/batten/pull/309) (ADR-027) at `0c07b674`.

## 1. The question

A person works with a coding assistant or another MCP client on their own laptop. The application they
author is deployed as a Databricks App that serves its declared operations as MCP tools
([CONTRACT-039](../contracts/CONTRACT-039-mcp-server.md)). The client must reach that server as the
person, never as a shared identity, and no application may carry sign-in or token code of its own.

CONTRACT-039 already names the answer and leaves it out of scope: "Sign-in belongs to the host; a
client that cannot sign in uses a local bridge that holds the person's token." This record designs that
bridge. The first application that needs it is an authoring application, in its slice on Databricks.
Nothing waits for it today.

## 2. What exists

| Piece | State | What the bridge needs from it |
| --- | --- | --- |
| `batten.mcp` (wheel `novirhyza-batten-mcp`, CONTRACT-039 slice 1) | On main. Catalog, call path, `serve_stdio`, `McpHttp` (stateless streamable HTTP, JSON only, revision 2026-07-28), on the official SDK `mcp` 2.4.0 | The protocol on both sides of the relay, from the same SDK |
| #302: `batten run BUNDLE --mcp-catalog FILE` | Open, ready for review, merge conflict with main. Its checks passed on its last run. Adds the `mcp` extra of `novirhyza-batten-local` (`novirhyza-batten-mcp==0.1.0a5`), in no host lock | The `mcp` extra, which the bridge ships in (4). The local host needs no bridge: its stdio server is already the client's command |
| #309: ADR-027, the `databricks-apps-mcp` profile | Draft, merge conflict with main, to merge after #302 | An App that serves MCP is prepared under that profile. The bridge adds nothing to it |
| The `/mcp` route of the Databricks host | Not built and not yet designed in a record. CONTRACT-039 "Not built" and ADR-027 decision 6 name it as the next slice | The App end of the relay (6, prerequisite P3) |
| The Databricks gate (`hosting/databricks/_gate.py`, `identity.py`, SD-022) | On main. The Apps proxy signs the person in and forwards `X-Forwarded-Email`, `X-Forwarded-User`, `X-Forwarded-Host` and, with user authorization, `X-Forwarded-Access-Token`. The gate checks the host name, the `Origin` on every method but `GET` and `HEAD`, and resolves the person from the headers; in `token` mode `WorkspaceMe` reads SCIM `Me` with the person's own token | Unchanged. It is the only verifier the bridge relies on |
| `databricks auth token --profile P --output json` | Used by `platform` (`rest_over_cli` in `_platform_cli.py`). The approver-identity plan lifts it into one helper, `hosting/databricks/_signin.py`, for the deciding operator commands | The person's token. The bridge uses the same helper |
| The container host (SD-038, draft #304) with registered issuers (SD-039, accepted, draft #305; slice 2 draft #312) | Designed, not built. Sign-in is the authorization-code flow with PKCE and a host session cookie, `HttpOnly`, `SameSite=Lax` | A way for a non-browser to present a session. It has none; see 3.3 |

## 3. The design

### 3.1 What the bridge is

**A stdio-to-HTTP relay that adds the person's own workspace sign-in to each request.** It is one
subcommand:

```text
batten-databricks mcp-bridge --profile <cli-profile> --app <app-name>
```

The person's MCP client starts it as a local stdio server, exactly as it starts `batten run ...
--mcp-catalog` against the local host. The client sees one shape on every host: a command on stdio.

- **Client side: stdio.** The SDK's stdio server transport on the process's stdin and stdout. Nothing
  else writes to stdout; diagnostics go to stderr.
- **App side: streamable HTTP, stateless, JSON only.** The SDK's streamable HTTP client transport, one
  `POST` per message to `https://<app-url>/mcp`, revision 2026-07-28 only, as `McpHttp` serves it. No
  `GET`, no stream, no session id.
- **It relays messages; it is not a server.** It does not hold the catalog, list tools, check
  permissions, choose idempotency keys or rewrite results. The client's `clientInfo`, `_meta` and
  `batten/idempotency-key` go through unchanged, so the App's audit names the person's own client and
  CONTRACT-039's key rules hold as they do for a direct HTTP client.
- **Where it runs.** On the person's own laptop, started by the person, for the client they chose. One
  person per process, like `serve_stdio`.

What it adds to each `POST`, and nothing else:

| Header | Value |
| --- | --- |
| `Authorization` | `Bearer <token>` from `databricks auth token --profile <cli-profile> --output json` |
| `Origin` | the App's own origin, `https://<app-url>` |

**The App's URL comes from the workspace, not from the command line.** At start the bridge asks
`databricks apps get <app-name> --profile <cli-profile> --output json` for the App's `url`, through the
same helper. The person's token is therefore only ever sent to an App of the workspace that issued it.
A URL that is not `https` is refused.

**Why `Origin`.** The gate refuses every `POST` whose `Origin` is not exactly the App's origin, and MCP
clients send none (CONTRACT-039, trust). The check stops a page in a browser from driving the App with
the person's cookies; a program outside a browser can already set any header, so the bridge sending the
App's origin opens nothing the check guards. The alternative, letting the gate pass a `POST` without
`Origin` on `/mcp`, would add a second rule to the gate; this record does not.

**What it stores on the laptop: nothing.** The sign-in stays where the workspace CLI keeps it, in the
CLI's own token cache, refreshed by the CLI. The bridge keeps the access token in memory and asks the
CLI again when the token is within 60 seconds of the `expiry` the CLI reports, or after the App answers
`401`. No file, no keychain entry, no environment variable is written. `DATABRICKS_TOKEN` and the SDK's
ambient credentials are not read: a job's or a notebook's credential is its run-as identity, not the
person (the approver-identity plan's rule).

**What it refuses, with a message on stderr and a JSON-RPC error to the client:**

- the CLI is missing, or the profile is signed out or its refresh fails: `sign-in needed: databricks
  auth login --profile <cli-profile>`;
- the App is unknown to the workspace, or has no URL;
- an answer that is a redirect (the Apps proxy's sign-in page): redirects are never followed, so the
  token never leaves the App's origin;
- an answer that is not `application/json`.

### 3.2 The identity: the App's own gate, and nothing else

On the Databricks App the person is whoever the Apps proxy signed in from the bearer token, and the
gate resolves them as it resolves a browser request: forwarded headers, the host name check, the
`Origin` check, and in `token` mode `WorkspaceMe` with the person's forwarded token, then admission
(roster, groups, invitations, SD-022 and SD-034), roles and the host's permission check on each call.

- **No second verifier.** The bridge verifies nothing and the App adds nothing for it. `WorkspaceMe` is
  the one check, on the App, as for every other request.
- **No second token path.** The token goes to the Apps proxy, which is the only thing that reads the
  `Authorization` header. The application sees the person through the forwarded headers, as today.
  The gate already removes `X-Forwarded-Access-Token` before the application sees the request (SD-038
  3.2); the `/mcp` route removes `Authorization` the same way, in case the proxy passes it on.
- **No way in the gate does not check.** The bridge listens on no port and sends no forwarded header.
  A caller who could forge forwarded headers could do so without it; the proxy overwrites them.
- **The audit is unchanged.** Frames say `via: mcp`, the client's own name, and the person.

### 3.3 The container host: a later slice

SD-039 signs people in with a host session cookie, `HttpOnly` and `SameSite=Lax`, after an
authorization-code exchange that the host makes with its own client secret. A program outside a browser
has no way to hold that session, and the host trusts no ID token whose audience is not its own client.
Reaching it needs a new door: for example, the bridge opens the host's own sign-in in the person's
browser with a loopback return (RFC 8252), the host creates an ordinary session row and hands its
handle to the loopback address once, and the sign-in source accepts that handle as
`Authorization: Bearer` where it accepts the cookie, so `identify` and `still_signed_in` read the same
row. That is one verifier, but it is a change to SD-039's source, its CSRF reasoning and its tests,
which is more than a paragraph. **It is a later record, after SD-038 and SD-039 are built.** The bridge
of this record is shaped for it: the relay takes the headers it adds from a sign-in part, and the
container host would add a second sign-in part beside the Databricks one, not a second relay.

### 3.4 Where it ships

- **The relay** is portable: `relay_stdio(url, headers)` in `batten.mcp`, where `headers()` returns the
  headers to add to the next request. It imports only the SDK, as `batten.mcp` does today. If the SDK's
  client transport needs its HTTP client imported to set per-request headers, that module joins
  `batten.mcp`'s third-party allowance in `scripts/boundary_model.py`; it is already installed with
  `mcp`. `relay_stdio` joins `scripts/public-api.json`.
- **The Databricks sign-in part** is `hosting/databricks/_signin.py` in `novirhyza-batten-local`, the
  helper the approver-identity plan creates for `databricks auth token`; the bridge adds `apps get` to
  it. One helper for every command that needs the person's own workspace token.
- **The command** is `mcp-bridge` in the `batten-databricks` script of `novirhyza-batten-local`, behind
  the `mcp` extra that #302 adds. Without the extra it says which extra to install, as `batten run
  --mcp-catalog` does.
- **No lock moves.** The bridge runs on a laptop, under no profile. The `mcp` extra is in no host lock;
  `databricks-apps`, `databricks-apps-mcp`, `databricks-operator` and `local`, their install files and
  digests are unchanged. No dependency is added: the SDK is already in the extra, and the `databricks`
  CLI is an executable outside the Python environment, as for `platform`. **Nothing widens a lock, so
  there is no lock decision for the owner.**

### 3.5 What an application declares

Nothing for the bridge. An application that serves MCP on a Databricks App does what #302, #309 and
the `/mcp` route define: it declares its `batten.mcp` catalog, and its deployment is prepared under
`databricks-apps-mcp`. A person can then reach it from their own tools once the operator has admitted
them, through the same roster, groups or invitations as for the browser. The App's user authorization
scopes are what `token` mode already needs; the bridge asks for none of its own.

## 4. How it is checked on this machine

The owner's rule: test locally, with stubs and local processes behind identical interfaces, self
served. Every stand-in below speaks the real interface; none is a branch in product code.

| Stand-in | Interface it keeps | Where |
| --- | --- | --- |
| A fake `databricks` executable, first on `PATH` | `auth token --profile P --output json` (`access_token`, `expiry`) and `apps get NAME --output json` (`url`), with faults: signed out (exit non-zero), refresh failing, expired token, unknown App | The fake workspace the approver-identity plan builds (its `auth token` and `Me` stand-ins); this adds `apps get` |
| An Apps proxy stand-in: a loopback ASGI process | Refuses a request without a known bearer with a redirect to a sign-in page; maps a known token to `X-Forwarded-Email`, `-User`, `-Host` and `-Access-Token`; overwrites any forwarded header the caller sent; removes `Authorization`; forwards to the App | New, beside the fake workspace, for every Databricks gate test that wants a real hop |
| SCIM `Me` | The same fake workspace, over plain HTTP; `WorkspaceMe` already takes `scheme` | Approver-identity plan |
| The App | The real Databricks host with the `/mcp` route, on PostgreSQL from pgserver | Integration, nightly |
| The client | The official SDK's `mcp.Client` over stdio to a `batten-databricks mcp-bridge` child process | Integration, nightly |

What the tests show:

1. A person lists and calls tools through the bridge, and each frame names that person, `via: mcp` and
   the client's own name; a second token is a second person.
2. A change with a client key is applied once across a retry through the bridge.
3. Signed out, refresh failing, an unknown App, a redirect and a non-JSON answer each end in the
   stated error; the redirect is not followed.
4. An expired token is fetched again, once, and the call succeeds.
5. A forwarded header sent by the client side never reaches the App as sent.
6. The bridge writes nothing under a temporary `HOME` and reads no `DATABRICKS_TOKEN`.
7. On every change, without PostgreSQL: `relay_stdio` against an in-process `McpHttp`, with the fake
   executable for the sign-in part.

**What only a real workspace can show**, recorded as not shown until a run on the development
workspace, which nothing here waits for:

- that the Apps proxy accepts the CLI's U2M token as `Authorization: Bearer` on a `POST` to an App;
- what `X-Forwarded-Access-Token` holds for such a request, and that `WorkspaceMe` accepts it;
- whether the proxy passes `Authorization` to the App;
- that a `POST` carrying the App's own `Origin` passes the proxy;
- what the proxy answers for a missing or expired token (`401` or a redirect);
- the `url` field of `apps get`, and the token's lifetime from the CLI.

## 5. Risks

- **The token on the laptop.** It is the person's own, held by the CLI as for every CLI command; the
  bridge adds an in-memory copy for the life of the process. Anyone who can write to the bridge's stdin
  acts as the person, as with `serve_stdio`; the person starts it for the client they chose.
- **Prompt injection through results** is CONTRACT-039's risk and unchanged: the bridge relays what the
  App answers.
- **A token sent to the wrong place.** The URL comes from the workspace that issued the token, only
  `https`, and redirects are not followed.

## 6. Slices

Prerequisites, merged first:

| | Item | State |
| --- | --- | --- |
| P1 | #302, local MCP over stdio and the `mcp` extra | Open, needs a rebase |
| P2 | #309, ADR-027 and the `databricks-apps-mcp` profile | Draft, after #302 |
| P3 | The `/mcp` route of the Databricks host: `McpHttp` mounted behind the gate from the release's declaration (CONTRACT-039 open question 1), `hosts` naming the App's host name, `Authorization` removed with the forwarded token | Not designed in a record; the next CONTRACT-039 slice. Medium |
| P4 | `hosting/databricks/_signin.py` and the fake workspace's `auth token` and `Me` stand-ins | Slice 1 of the approver-identity plan. If the bridge is built first, it creates both and that plan uses them |

This record's slices:

| Slice | Content | Size | Needs |
| --- | --- | --- | --- |
| 1 | `relay_stdio` in `batten.mcp`; `apps get` in `_signin.py`; `batten-databricks mcp-bridge`; the Apps proxy stand-in and the fake executable's `apps get`; tests 1 to 7; CONTRACT-039 "Not built" and ROADMAP lines; a guide section on configuring a client | Medium: about 250 lines of code and 350 of tests, two days | P1 to P4 |
| 2 | One run on the development workspace when it is signed in: the six points of section 4, and the record and guide corrected to what it showed | Small | 1, a signed-in workspace |
| 3 | The container host: the loopback session handoff of 3.3 and a second sign-in part for the bridge, in its own record | Medium to large, not estimated here | SD-038 and SD-039 built |

## 7. What needs the owner

1. **Is the container host a later record (3.3)?** Recommendation: yes. The first need is on
   Databricks; the container host's sign-in is not built, and reaching it needs a change to SD-039's
   source that deserves its own review.
2. **Does the bridge ship in `novirhyza-batten-local`'s `mcp` extra, rather than a wheel of its own?**
   Recommendation: the extra. A person who authors locally has already installed it for `batten run
   --mcp-catalog`, and a separate wheel would be a second package for one command. No lock widens
   either way.
