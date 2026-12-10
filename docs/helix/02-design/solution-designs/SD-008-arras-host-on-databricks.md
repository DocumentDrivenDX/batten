---
ddx:
  id: SD-008
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-019
      kind: informed_by
    - id: CONTRACT-018
      kind: informed_by
    - id: ADR-013
      kind: informed_by
    - id: ADR-017
      kind: informed_by
    - id: SD-002
      kind: informed_by
---

# SD-008: The smallest Arras host Batten could own, on Databricks

**Status**: Design for approval. Nothing in it is built, and nothing here has run on a
workspace. The owner is decided (section 9, item 1: Batten owns a reference host); the version
policy and the shape of the host are still open, the remaining decisions in section 9.

## 1. Why

`batten.ontology.arras_http` (CONTRACT-019) calls an Arras host's operator surface from the
Databricks host. It is tested against a fake host (`tests/ontology/stub_arras.py`) only. The
ontology guide lists what the host must meet and says nobody builds it. This design names the
smallest host that would meet it, so the ontology service can run on Databricks: a Databricks
App beside the Batten host, backed by Lakebase, using the permission ledger and bindings Batten
already has.

## 2. What Arras is today (read-only, 2026-12-10)

Read from a local checkout (tag v0.8.0), `origin/main` (`pyproject.toml` says 0.9.0), the GitHub
releases (latest v0.8.1, 2026-11-09) and PyPI (`arras` 0.8.1). The checkout is behind PyPI; where
this section says "0.9.0" it is main, not a release.

- **What it ships.** A Python library (`arras`, Python 3.11 profile, beta, MIT OR Apache-2.0),
  the base install needing only `graphql-core`. Extras: `truss` (`truss-toolkit[native,query]==0.0.50`),
  `umf` (`umf-core==0.10.5`), `devhost` (uvicorn), `otel`. A React operator console built into
  the wheel.
- **Its "operator surface"** is `arras.operate.create_app(arras, principal_for_request=...)`: an
  ASGI app, in-process Python, that binds `validate`, `invoke`, `batch`, change and load reads.
  It writes nothing except invoking a declared action, holds no credential and decides no access:
  every call runs through `arras.session(principal)` and the backends decide. The host may narrow
  it with `authorize_action` and `authorize_operator`. `arras.ui.create_app` mounts the built
  page, the console (read-only GraphQL, `arras.console`) and the operator surface behind one ASGI
  app at `base_path`.
- **Its "server".** There is none for production. `python -m arras.devhost` runs the same apps
  under uvicorn on loopback only, authenticating nobody (a header names the person), over fakes
  or a throwaway or dev-URL Truss. `arras.ui` has no run command. The README says the host
  "authenticates people and maps them to a principal; Arras never does".
- **`Principal`** is `(user, token, groups, admin)`. The host builds it per request.
- **Backends.** `memory` and `memory_replica` (tests, sandbox, devhost) and a Truss adapter that
  connects to PostgreSQL per person: role `principal.user`, password `principal.token`
  (`adapters/truss/endpoint.py`), TLS `verify-full` for a non-local host. The Ashlar adapter is
  not built. Truss is installed in the database by Arras's lifecycle step ("install-or-verify",
  explicit upgrade), with module access given by role.
- **What it reads through Truss.** Everything for a module placed on the Truss backend. Arras's
  own architecture puts Truss on its own Lakebase project, separate from the host's database
  (its ADR-012), and its portability row names PostgreSQL 18.6 as Truss's tuple.

Not read: the Truss source, so which server versions Arras's pin (`truss-toolkit` 0.0.50)
admits is **unverified**. Batten's own Truss graph provider uses `umf-truss` 0.0.58, which installs on Lakebase
with the explicit platform-grantee setting (`graph-truss` entry; 0.0.57 admitted 18.6 only).

## 3. What "an Arras host" has to do

The host is the program that owns the things Arras says it does not:

| Duty | Detail |
|---|---|
| Compose `Arras` | A registry with the module's UMF document, a placement (which backend is the record store for each module), the backends and the Truss connection source |
| Mount the surface | `arras.operate.create_app(...)` (or `arras.ui.create_app` if the console is wanted) under the `base_path` the Batten binding names |
| Authenticate the person | `principal_for_request(request)` reads the header named by the binding's `credential_header` and returns that person's `Principal` with their own backend credential; it must not accept an identity header from the Batten app as a person |
| Narrow access | `authorize_action` limited to the declared actions; `authorize_operator` for who may call the surface at all |
| Provision the backend | Install or verify Truss in the Lakebase database, create person and module roles, load the UMF module revision |
| Run | An ASGI server on the App's port with TLS ended by the Apps proxy, health and shutdown behaviour |
| Meet the wire | The shapes in the ontology guide, "What the Arras host must meet" (items 1 to 5): Arras's `operate` app is what the fake in `tests/ontology` imitates, and that equivalence is checked by test in section 7 |

## 4. Who owns what

Decided split (section 9, item 1):

| Part | Owner | Why |
|---|---|---|
| `arras.operate`, `arras.ui`, the wire shapes, the Truss adapter and its lifecycle, `Principal` | Arras | Already there; the host adds nothing to them |
| A deployable host program (the composition in section 3, an ASGI entry, the Databricks identity mapping, an `app.yaml`) | Batten, as a reference example outside the portable packages | It needs the Apps header contract that Batten already studies (`batten.hosting.databricks.identity`) and the egress binding Batten already tests against; Arras says it will not authenticate people |
| The gateway secret, the Apps CAN USE grant, the Lakebase project and roles, the UMF module document | Operator | Workspace resources; SD-002 scopes platform provisioning out of the code |
| The person-token to Lakebase-role mapping | Operator, with a documented rule | Section 5, risk 3 |
| Truss (version admission, psycopg pin) | Truss | ADR-017: Batten does not downgrade or fork |

The alternative is that Arras ships the entry point (a production `serve` module). That is less
code for Batten and more for Arras, and it is the only way the host stays in step with Arras
releases without Batten doing it. It is not decided here.

## 5. The smallest slice

Two steps, each a stop point.

### Step A: the host over the in-memory backend (no Truss, no PostgreSQL)

An App that mounts `operate.create_app` over `memory` with a small fabricated UMF module (the
shape of Arras's `examples/pizza`), maps the Apps forwarded headers to `Principal`, and does
not verify the person token: the memory backend never presents it to anything that checks it.
Like Arras's devhost, it trusts its caller to name the person, so any caller with CAN USE can
be served as any person. It therefore serves fabricated data only, and it must not hold real
ones. Its data does not survive a restart; it is a reachability host, and
the ontology service on Databricks should be described as running against a non-durable backend
at this step.

What it settles, because nothing else can:

1. The Batten app's service principal can call it (CAN USE), and the gateway bearer works.
2. The Apps proxy passes the person header (`credential_header`) from the Batten app to the second
   app, and what that token is (the first unconfirmed item in the ontology entry's gap).
3. The wire: a real `operate` answers what `ArrasHttpBackend` reads (`freshness`, receipts,
   error types), including truncation and idempotent replay.

### Step B: Truss on Lakebase (durable)

Replace `memory` with the Truss adapter on its own Lakebase project: the person's token as the
role password, install or verify Truss, load the module. The ontology service is then durable and
every read is as that person.

Step B depends on:

- **PostgreSQL 18.6 exactly, if Arras's Truss pin has the same tuple check as 0.0.57.** Lakebase
  reports 18.7. Batten's own graph provider now runs on Lakebase with `umf-truss` 0.0.58, with
  the install's platform-grantee setting on (`graph-truss`, 2026-12-10). Unverified for
  `truss-toolkit` 0.0.50: step B starts with one read-only probe of that.
- A Truss release the host's environment resolves with the Arras pin. The host is a separate App
  with its own environment, so it does not hit ADR-017's conflict with `novirhyza-batten-local`
  (Batten's app never imports Arras), but it needs a consistent `arras[truss]` cohort.
- Whether a Databricks person token works as a Lakebase role password with the person's email as
  role name. Arras's design assumes it; Batten's runs used the workspace identity and a service
  principal, not a person.

### What it reuses from Batten

- `ArrasHttpBackend`, `ontology_binding` (`hosting/databricks/_ontology.py`) and its settings
  schema, unchanged.
- The permission ledger: `ontology/read/<module>` and `ontology/invoke/<action>` stay the gate on
  the Batten side. The Arras host does not duplicate it; it applies `authorize_action` as a
  narrowing and Arras applies the person's backend rights.
- `DatabricksIdentities` and the `TokenVault`: the Batten app already holds the person's forwarded
  token for one request and hands it only to that person's call.
- Egress `Transport` (TLS 443, public-address policy), the secret source for the gateway bearer.
- Service binding (CONTRACT-009): the host is an exported service. The binding store passed its
  tests on Lakebase; the Batten host has not served it. Registering the Arras host there instead
  of in an operator's settings is not part of this slice.
- `scripts/workspace_apps.py`, `workspace_host.py` and `workspace_graph.py` as the pattern for an
  operator-run workspace script that deletes what it creates.

### What it does not do

- It does not give Arras an adapter over Batten tables. Relational and ontology data stay in
  separate stores, as CONTRACT-019 says.
- It does not share Batten's Truss graph (`batten.data.graph/1`): different Truss installations,
  different databases, different modules (an ontology module is not a Batten graph spec).
- No Ashlar replica, no `bulk` consistency, no Truss to Ashlar feed.
- No MCP, no UI beyond what `operate` serves, no service-binding discovery through Arras.
- No change to `batten.ontology.arras_http` unless step A shows the wire differs.

## 6. Identity and permission checks

1. The Batten host resolves the person and holds their forwarded token (existing).
2. `ArrasHttpBackend` calls the Arras host with the gateway bearer in `Authorization` and the
   person's token in `credential_header` (existing).
3. The Arras host's `principal_for_request` reads only `credential_header` and derives `user`
   from it, never from a header the Batten app sets. In step B the database login is the
   verification: the token is the role's password, so a forged one fails to connect. In step A
   nothing verifies it (section 5), so step A is fabricated-data only; a host that wants more
   would check the token against the workspace's current-user call, as the Batten identity
   module does, which is not proposed here. Without it, `None`, and the
   surface answers 401.
4. `authorize_operator` is the host's decision that a principal may call the surface; the
   recommendation is that the gateway principal and Batten's person set are the only callers, and
   the backends decide the rest.
5. A missing person token never falls back to a service identity (existing rule, Batten side).

## 7. Test plan

| Check | Where it can run | Status |
|---|---|---|
| Compose the Arras host program, call it through `ArrasHttpBackend` over a loopback socket, memory backend, with the real `arras.operate` | CI job (no PostgreSQL) that installs `arras` from PyPI at a pinned version | Not built; the first test that is not a fake |
| Wire conformance: every response shape the guide lists, from a real `operate` | Same job | Not built; replaces reliance on `stub_arras.py`, which stays |
| Truss on PostgreSQL 18.6 with the Arras Truss adapter and the host's principal mapping | Native job on pgserver (Linux or macOS, Unix socket), as in the existing integration tests | Not built; run nightly |
| Gateway bearer, CAN USE, person header through the Apps proxy, the token's nature | Workspace run under SD-002 (operator-run script that deletes what it creates) | Not built |
| Truss on Lakebase, person token as role password | Workspace run; blocked on the server-version admission | Not built |
| Cross-app: Batten host to Arras host as one person, then as a person with no rights | Workspace run | Not built |

Only the first three are possible without a workspace. Nothing here is a test of Databricks
behaviour until the workspace rows run.

## 8. Risks

1. **Pinned to a moving target, so drift.** Batten pins the wire to what it reads; Arras changes
   it on its own cadence (0.8.1 is released, 0.9.0 is on main). The real-`operate` test in
   section 7 is the detector, and it needs a pinned Arras version in CI.
2. **Server version.** If Arras's Truss pin has Truss 0.0.57's exact tuple, step B waits for the
   Truss fix. Step A does not.
3. **Person token as database credential.** Lakebase roles for people are not something Batten
   has run. If tokens do not work as role passwords, step B needs a design change (a service
   identity would break the "calls run as the person" rule, so that is a user decision, not a
   fallback).
4. **The Apps proxy.** Whether the second app sees the person header, and whether CAN USE for a
   service principal is enough, is unverified (ontology entry gap).
5. **Two bearer credentials per call** and a token about 1.3 KB (identity module note) near
   header limits.
6. **Cost and cold start.** A second App and a second Lakebase project, with a suspend delay on
   first read. Unmeasured.
7. **Python 3.11 only** is Arras's supported profile; Batten supports 3.11 up to but not
   including 3.14. The host is its own App, so this is contained, but it is a separate
   environment to qualify.

## 9. Decisions for the user

1. **Owner. Decided (2026-12-10): Batten owns a reference host.** Options were: Batten owns a reference host (recommended: smallest, no cross-repo dependency, and
   the identity mapping lives where the Apps header study already is), or Arras ships a production
   `serve` entry and Batten only configures and deploys it, or an operator owns it entirely.
2. **Should Arras ship a server?** If yes, it implies Arras taking on Databricks Apps header
   knowledge or an injectable mapper; if no, Batten's reference host is permanent code to keep in
   step.
3. **Where the reference host lives:** `examples/` in this repository (not a published package),
   a new package, or a separate repository.
4. **Version policy:** pin one Arras release for the host (0.8.1 is the latest release; 0.9.0
   is on main, unreleased as far as the releases list shows) and which Truss pin, and whether CI
   installs Arras from PyPI.
5. **Step A first.** Approve stopping at the non-durable host until Truss admits Lakebase's
   server version, or defer the whole thing.
6. **Person credential for Lakebase.** Confirm "calls run as the person" holds for the database
   too, accepting that step B is blocked if tokens are not accepted as role passwords.
7. **Workspace run scope:** the dev workspace only, one App, one Lakebase project, deleted after,
   as in SD-002.

## 10. Not built

Everything in this document. Today the repository has the client (`arras_http`), the
`ontology_binding`, the in-process adapter and a fake Arras host.
