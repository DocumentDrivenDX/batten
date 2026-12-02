# Batten services (draft inventory)

Status: draft for review. This lists what Batten provides **today (0.1.0a3)**, taken
from the packages, `scripts/public-api.json`, CHANGELOG and READMEs. Designed but
unbuilt services are in [ROADMAP.md](../ROADMAP.md) and are not listed as provided.

## What counts as a service

A Batten **service** is a named, documented boundary that an app or host consumes:

1. an import path whose public names are listed in `scripts/public-api.json`,
2. a package that ships it, and
3. a contract that says what it promises, what it does not, and how a consumer gets it.

A service is **shipped** only when all three exist and CI exercises it. Anything else is
**designed** (a contract or ADR exists) or **requested** (no contract).

The machine-readable source of truth is [services.json](services.json), checked by
`scripts/check_services.py` in `scripts/check.py`. Each entry has a `kind`:

- **capability**: an app can require it by interface ID and version (for example
  `batten.storage.objects/1`). The ID must appear in the service's contract. Today only
  object storage ships as a capability; messaging and platform assets are designed, and
  service binding has no ID yet.
- **module**: SDK or host machinery an app never requires (contracts, runtime, tables,
  ASGI, the UMF/PostgreSQL provider, the local host, Lintel exposure).

## Shipped services

| Service | Import | Package | What it does | Does not do |
|---|---|---|---|---|
| Operation contracts | `batten.contracts` | `novirhyza-batten` | Value types and ports: `Actor`, `Operation`, `OperationCall`, `OperationOutcome`, `Identity`, `Observations`, `Execution`, `HostConfig`, `HostServices`, selected-execution ports | Implements nothing; no platform or native imports |
| Host runtime | `batten.runtime` | `novirhyza-batten` | `Host` / `create_host`: admits an artifact, checks identity per operation, captures audit observations, bounds concurrency and timeouts, dispatches to an `Execution`, drains scopes on shutdown | Does not authenticate users, store data or serve HTTP |
| Table port | `batten.tables` | `novirhyza-batten` | `TablePort`: `prepare`, `execute(actor, operation, inputs, ...)`, `aclose` | No provider; see UMF/PostgreSQL |
| ASGI transport and app registry | `batten.asgi` | `novirhyza-batten` | `create_app` (loopback `/api/session`, `/api/operations/{operation}`, static assets), `create_registry` (app listing), local identities and sessions | Loopback development only; not production authentication |
| Object storage | `batten.storage`, `batten.storage.local` | `novirhyza-batten-storage` | Scoped byte objects: conditional writes, pinned range reads, SHA-256 verification, bounded listing, multipart uploads, host-supplied `Limits` and `Authority`; local managed-directory provider | Only the local POSIX provider; no cloud adapters; bytes and metadata rows are not transactional |
| UMF/Weft table provider | `batten.umf_postgres` (+ `.local`, `.generated*`) | `novirhyza-batten-local` | `UmfTableProvider` implements `TablePort` over UMF/Weft tables on PostgreSQL 18, including generated read, batch, command, relationship and connection routes | PostgreSQL 18 via pgserver only; no Truss or graph storage |
| Local host | `batten.hosting.local` | `novirhyza-batten-local` | `LocalApplication`, `LocalSettings`, `LocalRuntime`: composes host, tables, ASGI app and a local PostgreSQL cluster | Not an embedded or production host |
| Lintel GraphQL exposure (optional extra) | `batten.lintel`, `batten.lintel.asgi` | `novirhyza-batten-local[lintel]` | Exposes configured operations and records over Lintel GraphQL; every request crosses the host's admission, permission and audit gates | Requires pinned `lintel-api`; verify scope against the "Lintel" note below |

## Not provided today

Messaging, jobs and schedules, notifications, realtime, secrets, identity providers beyond
the local stub, remote object stores, platform assets, service discovery and binding,
Arras, Tether and Truss integration, and ux-builder binding. Messaging, platform assets,
service binding and host profiles have contracts (CONTRACT-004, -007, -009, -010) but no
shipped code. No capability interface ID such as `batten.storage.objects/1` appears in
code today; those IDs exist only in the contracts.

## How each service is documented for consumers today

| Service | Consumer-facing doc | Normative contract | Gap |
|---|---|---|---|
| contracts, runtime, tables, asgi | README quickstart; `guide/developer/{hosting,composition}.md` | CONTRACT-001 | No per-name API reference |
| Object storage | `packages/batten-storage/README.md`; `guide/developer/integrations.md` | CONTRACT-006, CONTRACT-100 | README is the only usage doc; not linked per name from `public-api.json` |
| UMF/Weft provider, local host | README; `guide/developer/hosting.md`, `example-approval-desk.md` | CONTRACT-012 | No standalone provider README |
| Lintel exposure | CHANGELOG line only | none found | No guide or contract |

## Findings to resolve before this is authoritative

1. **Lintel status is inconsistent.** CHANGELOG and `public-api.json` ship `batten.lintel`
   and a `lintel` extra, but README says there is no Lintel integration and ROADMAP lists a
   Lintel GraphQL API as unbuilt. One of them is stale.
2. **`public-api.json` is names only.** It does not say which service a name belongs to,
   its status, or where it is documented.
3. **No machine-readable service list.** Status lives in prose across README, ROADMAP,
   contracts and the guide.

## Requesting a service

A request is a pull request that adds one entry to [services.json](services.json) with
`status: "requested"`. `scripts/check_services.py` validates it. Twelve capabilities from
the platform catalog proposal are already listed this way, so use one as the template.

Required fields:

| Field | Meaning |
|---|---|
| `id` | Short unique name |
| `kind` | `capability` if an app declares a requirement on it, otherwise `module` |
| `interface` | For a capability, the proposed `{id, version}`, for example `batten.notify` and `"1"` |
| `summary` | What it would do, in one sentence |
| `request.problem` | The need, as an app author states it |
| `request.needed_when` | The app behavior that triggers the need |
| `request.origin` | Where the request came from |
| `request.overlaps` | Optional ids of existing services it may duplicate or replace |
| `gaps` | What is missing, for example "No contract yet" |

A requested entry claims no package, imports, contract, guide or tests. The proposed
interface ID has no standing until a contract declares it.

Lifecycle:

1. **requested**: the entry above.
2. **designed**: a contract exists that declares the interface ID and version (the check
   fails if the contract does not contain it), and `request` is removed.
3. **shipped**: a package, public imports, tests and a guide (or a listed gap) exist, and
   every module is in `scripts/public-api.json`.

Open decisions the inventory does not settle: whether the table port and identity port
become the `relational-data` and `identity` capabilities or stay modules, how interface
versions change, and where each interface's `settings` schema lives.
