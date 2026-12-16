---
ddx:
  id: batten.gap-analysis-lakebase-databricks
  type: gap-analysis
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.architecture
      kind: informed_by
    - id: SD-002
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-017
      kind: informed_by
    - id: CONTRACT-024
      kind: informed_by
    - id: ADR-018
      kind: informed_by
    - id: ADR-021
      kind: informed_by
---

# Gap analysis: Lakebase and Databricks bindings

**Status**: Analysis and proposed plan, 2026-12-14, against main `a984e91`. Nothing here is built
by this record. [SD-002](solution-designs/SD-002-databricks-provider-inventory.md) stays the
per-capability inventory; this record compares the code with what one real consumer needs.

**Consumer.** [Quoin](https://github.com/DocumentDrivenDX/quoin/blob/main/docs/helix/02-design/architecture.md),
an agent application. It is the ASGI root of a Databricks App and opens an embedded batten host. It
needs one Lakebase database with three schemas (application, `batten_store`, `batten_agent`),
governed reads and model calls as the signed-in person, and per-person authorization.

**Short answer.** The pieces for a *standalone* host exist, and most have touched a real workspace.
Four things stop an embedded agent application:
1. there is no embedded host;
2. UMF tables do not install on Lakebase, and the host never serves them;
3. the person's token reaches only governed data, for 30 seconds;
4. audit stays on the App's local disk.

## 1. What exists today

Paths are under `packages/batten-local/src/batten/` unless they start with `packages/`.
"Workspace" means an operator-run script against the dev workspace, as recorded in
`CHANGELOG.md` and `docs/services.json`; those runs were not repeated for this record. "Fakes"
means tests only. For this record, the 373 unit tests for these areas were run and pass.

| Area | Code | Evidence |
| --- | --- | --- |
| Lakebase credential and endpoint pin | `lakebase/_credentials.py`, `lakebase/_endpoint.py` | Workspace: a serverless job, then the host App as its service principal (`scripts/workspace_host_build.py` binds it). Not past one token's lifetime |
| Connection: `verify-full`, fresh password per connect, retry only before a session | `umf_postgres/hosted.py` | Workspace, job |
| Store pool, runtime role, migrations by a separate identity | `postgres/_source.py`, `postgres/_migrate.py` | Workspace, job and App (52 store tests). The separate-provisioner, privilege and ledger-integrity tests run on local PostgreSQL only |
| Prepared worker (one release format) | `umf_postgres/local/hosted_worker.py` | Workspace, as an App |
| UMF tables on a hosted database | `umf_postgres/hosted_tables.py` | **Install refused** on the workspace (`external-authority-present`, umf#201). Otherwise a local TLS fake |
| Identity gate, token check, group roles | `hosting/databricks/identity.py`, `_gate.py` | Workspace, as an App. Removal from a group and nested groups not run |
| Standalone host, ledger, approval app | `hosting/databricks/__main__.py`, `_capabilities.py`, `approval.py` | Workspace, as Apps, with a stand-in worker. Results were read by hand; the script asserts nothing |
| Governed SQL | `packages/batten/src/batten/governed/databricks.py` | Workspace with a person's token, from a laptop. Permission-denied mapping never exercised. Not run inside an App |
| Jobs backend and entry point | `packages/batten/src/batten/jobs/databricks.py`, `hosting/databricks/_job.py` | Backend: workspace. Entry point `batten-databricks job`, and any run as a service principal: fakes only |
| Secrets | `packages/batten/src/batten/secrets/databricks.py` | Workspace. The host's own use of it has not run |
| Model provider | `packages/batten/src/batten/model/https.py` | **Fakes only** |
| Bundle provider | `packages/batten/src/batten/platform/databricks.py`, `hosting/databricks/_bundle.py` | Workspace, with a SQLite ledger |
| Agent sessions, tools, store, web API | PRs #81 to #84 (open) | Scripted model and local PostgreSQL. The API is mounted by the local host only |

Found while reading, and not recorded elsewhere:

- **`HostedTables` is served since slice 7's first part**, by both hosts, on local PostgreSQL only. UMF
  still refuses to install on Lakebase.
- **A slow governed write can be applied and reported as retryable.** `DatabricksSql._call` waits
  30 s once. A recognised permission error becomes `permission_denied`. Every other state except
  `SUCCEEDED`, including still running, becomes `unavailable`, which CONTRACT-017 marks
  "Retry: Yes". It neither polls nor cancels.
- **The UMF table path has no connection limit.** `HostedConnection.session` holds one of eight slots
  (`umf_postgres/hosted.py:160`), but `HostedTables._connect` calls `aconnect` directly
  (`hosted_tables.py:104`), so each concurrent call opens another connection.
- **Two paths still take a static DSN**, so they lose the database when a one-hour token ages
  out: the approval app (`approval.py:124`) and the agent store in PR #82 (`_store.py`, `agent_store`).
  `provision_stores` also does not pass the password callback `migrate` accepts.
- **Records lag.** The `lakebase` entry in `services.json` still says it never ran inside an App.
  `jobs.md`, `governed-data.md` and the Lakebase section of `hosting.md` still say
  nothing ran on a workspace. Fix them in the slice that touches each.

**Item 9.** CONTRACT-017 v2 (delegated credentials) and audit export have no public branch or PR as
of this date. Slices 3 and 6 below are the places they land; whoever holds item 9 should own those
contract amendments.

## 2. Need and gap, per capability

### Lakebase store

| Need | Today | Gap |
| --- | --- | --- |
| OAuth token connection, TLS, rotation | Built; Lakebase checks expiry at login only | **Partial**: the two static-DSN paths above |
| Pooling | Store pool of 8, connections retired at 45 min. The prepared worker opens a connection per call, 8 at most. `HostedTables` opens one per call **with no limit** | **Partial**: cap the async table path; no total across pools and instances. Lakebase's PgBouncer endpoint is untested with `SET LOCAL ROLE` |
| Migrations under a non-owner runtime role | Built for `batten_store`; PR #82 does the same for `batten_agent` | **Partial**: three commands, no single ordered step |
| UMF application tables | Refused on Lakebase | **Partial**: both hosts serve them, and UMF 0.10.20 has `toleratedFunctions` for the install; both tested on local PostgreSQL. Lakebase still refuses the install: its functions grant platform roles rights on new objects, which waits on UMF accepting named grantees |
| Three schemas in one database | `store_refuse_change()` is executable by PUBLIC, which UMF's check also refuses | **Built**: revoked. pgvector's functions trip the same check, so `stores-migrate` closes them when its login owns them. On Lakebase the platform does: the operator accepts them with `--platform-extension vector`, and UMF still refuses a table install or upgrade while they are open |
| Branch and endpoint | The endpoint is pinned in the host document. Role names are fixed, so one branch per application | **Covered** for one application per branch |
| Rows enforced per person | UMF row policy with the person as session identity, under the service principal's login | **Partial**: no per-person database login. The `related` rule is unproved here |

### Databricks App hosting

| Need | Today | Gap |
| --- | --- | --- |
| Application is the ASGI root, batten embedded | `prepared.py` mounts extra routes, but batten is the root | **Missing** (CONTRACT-004 `embedded`) |
| Person from headers, checked against the token | Built | **Covered** |
| Deny by default | An action with no `authorization` is admitted for every person on the roster (`_deployment.py:369-391`), and for every fixture actor in the local prepared runner (`hosting/local/_app_cli.py:273-280`). An empty grant map also allows everything (`identity.py:431-436`), though a release with no actions has only the snapshot to allow | **Missing**; decided, in slice 2 (decision 4) |
| Admission by group | Roster only; a group adds roles but admits nobody | **Missing** |
| OBO token for a whole streamed turn | Held 30 s (`identity.py:69`) | **Missing** |
| Declared user scopes | Nothing sets or checks `user_api_scopes` | **Missing** |
| Secrets and resources | `app.yaml` examples; scope source | **Partial**: the examples use a static DSN |
| Health and readiness | `Host.readiness()` returns the lifecycle state. The gate refuses an unauthenticated health check | **Missing** |
| Static assets | Three fixed files in the standalone host | **Covered by the application** once embedded |
| Several instances | Realtime relay built. The Apps proxy ended streams at about 300 s | **Partial**: agent follow must survive a reconnect and an instance change |

### Unity Catalog

| Need | Today | Gap |
| --- | --- | --- |
| Reads and writes as the person | Equality filters, one table, 1,000 rows | **Partial**: the uncertain-write defect; result chunks are not followed |
| Operator-approved joins and aggregates | None | **Missing**: named statements |
| What may this person read | None | **Missing**: a grants report. It informs and never authorizes |
| Volumes | `read_range` and plain writes | **Partial**: conditional writes need Files API 3.0, off on the dev workspace |

### Model serving (CONTRACT-024)

| Need | Today | Gap |
| --- | --- | --- |
| Serving endpoint as an alias | `ChatCompletionsBackend` speaks the route | **Partial**: never called live; no token source for the App's own identity |
| Tools and streaming | PR #81, over Tether's adapter | **Partial**: not merged, not run on Databricks |
| Call as the person | PR #81 has `identity: caller` and takes a token source; nothing on Databricks supplies one | **Partial** |
| Budget across instances and restarts | In memory | **Missing** |
| Reach the workspace host | Egress refuses private addresses | **Unknown** where the workspace resolves privately inside an App |

### Jobs and schedules (ADR-018)

| Need | Today | Gap |
| --- | --- | --- |
| Platform schedule and runs, as the application | Built | **Partial**: entry point not run as a service principal |
| Schedule that acts for a person (Quoin BFR-03) | Excluded by ADR-018 decision 2 | **Deferred** (decision 2) |

### Observability

| Need | Today | Gap |
| --- | --- | --- |
| Durable audit before an effect (CONTRACT-001, CONTRACT-004) | `Host` captures `started` first and refuses with `capture_unavailable` if that fails. But the record is `audit.jsonl` on the App's own disk (`hosting/local/_observations.py`), and governed and egress calls capture only their outcome | **Partial**: no record that survives the App; no capture before a capability's own effect |
| Traces and audit reach a collector | None; `spans.jsonl` is local | **Missing** |
| `traceparent` on model and egress calls | None | **Missing** |
| Refusal reasons in frames | Request-gate refusals carry a reason class (`_gate.py:35-44`). PR #82 keeps Tether's `reason` (`_audit.py`). `Host._refuse` records the status but not its code | **Partial**: add the code to host refusals |
| Application attributes (engagement, workflow) | None | **Missing** |

Databricks Apps can export OpenTelemetry to Unity Catalog tables, and it sets the collector
variables in the App ([documentation](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/observability)).
A standard OTLP exporter would therefore serve both that and an operator's own collector. An
export is a copy: it does not replace the durable audit record.

## 3. Plan

Each slice is one PR or a short stack, ships alone and has CI tests with fabricated data.
"Workspace" is the scripted run that must pass before `services.json` claims it. New scripts assert
their results. A slice marked with a prerequisite does not start before it.

| # | Slice | Amends | CI, no workspace | Workspace |
| --- | --- | --- | --- | --- |
| 1 | **Always-fresh credentials, one provision step.** *Prerequisite: PR #82 (stacked on #81), which adds the agent store.* Password source in the agent store, approval app and provisioning. One ordered provision command for `batten_store` and `batten_agent`. Revoke PUBLIC execute on store functions. Cap the async table path; one connection budget | ADR-021, CONTRACT-033 store | TLS fake with expiring passwords. Local PostgreSQL 18 with both batten schemas and a fixture application schema as the third. More concurrent table calls than the limit: open connections never exceed it, and waiting calls finish | The two batten schemas only: provision as one identity, serve as an App's principal past one hour |
| 2 | **Embedded host.** A factory the application opens in its lifespan: gate, capabilities and drain. Operations deny by default on this host, the standalone host and the local prepared runner, in the same release: an action with no `authorization` is refused before dispatch, from one grant map built in the release preparation all three share (`_prepared` in `hosting/local/_app_cli.py`). A durable, append-only audit component in `batten_store`, written before every effect, capability effects included. Readiness report; liveness needs no identity. Example App with `app.yaml` | CONTRACT-004, CONTRACT-001, CONTRACT-035 rule 7 | A small ASGI app with fabricated forwarded headers on local PostgreSQL. **Capture failure**: before an effect the call is refused and the provider is not called; after one, a mutation is `uncertain`. **No grant**: one release with an action that has no `authorization`, one with `roles` and one with `policy`, run through the local prepared runner, the standalone host and the embedded host. On each, the first is refused and the worker is not called; the `policy` action still reaches the worker; the `roles` action runs for a person who holds the role. As a job function, the first is refused too. An empty map allows only the snapshot | Deploy the example; health, identity, restart and drain; audit rows survive the restart |
| 3 | **Person credentials.** Hold until the response ends, the token nears expiry or a ceiling is reached. Named purposes: governed, model, approved egress. Report missing scopes | CONTRACT-017, CONTRACT-024, CONTRACT-029 | Fake clock, token and model server; a 120 s stream; two people at once | An App with user scopes; one governed read as the person |
| 4 | **Agent on Databricks.** *Prerequisites: PRs #81 and #82.* Mount the agent API behind the gate. Serving endpoint alias as person or application. Durable spend | CONTRACT-024, CONTRACT-033 | Fake serving endpoint; local PostgreSQL | One model call as the person, then one streamed turn with a tool call; reload past 300 s; two instances |
| 5 | **Governed SQL v2.** Poll, cancel, an uncertain outcome for writes, chunks, named statements, grants report | CONTRACT-017 | Fake statement API with slow and chunked results | Two people with different grants on one scratch table |
| 6 | **Audit export.** OTLP exporter, `traceparent`, application attributes, codes on host refusals | CONTRACT-001 | Local OTLP receiver. **Collector outage**: the call succeeds, the drop is counted, and the durable record is complete | Spans land in scratch Unity Catalog tables |
| 7 | **UMF tables on Lakebase.** *Prerequisite: a UMF release with `toleratedFunctions`.* Pass the named functions, serve `HostedTables` from both hosts | CONTRACT-001 relational row | Local PostgreSQL with the three Lakebase functions recreated and a real UMF install beside both batten schemas | `tests/relational/test_workspace_tables.py`. Then, **after slices 1, 2 and 7**, the combined proof: UMF, `batten_store` and `batten_agent` in one Lakebase database, served by slice 2's App |
| 8 | **Platform jobs only.** The Databricks scheduler fires; the `batten-databricks job` entry point runs as a service principal, under the application's batch identity. No job acts for a person | ADR-018 | Entry point with a fabricated principal: it runs declared functions only, and a person's identity or token is refused | One scheduled run as the principal, with its audit record |

**Deferred: schedules that act for a person.** They are not planned, so Quoin's BFR-03 stays
deferred. No slice builds a host schedule tick or a leased run store.

**What deny by default changes for existing hosts** (slice 2):

| Host or example | Effect |
| --- | --- |
| Standalone Databricks host | **An action with no `authorization` stops working.** Today every person on the roster may call it. UMF's schema requires the field, but release preparation does not check it. Actions with `roles` do not change. A `policy` is an explicit declaration, so it still goes to the worker |
| Local prepared runner (`batten run` on a bundle with `prepared.json`) | **The same break.** Today it grants every declared action to every fixture actor. Actions with `roles` or `policy` still reach the worker, which checks them |
| Jobs on Databricks | **The same break** for a job function whose action has no `authorization`. Today the service principal may run any declared job function |
| A release with no actions | No change. Preparation requires the operation list to equal the action ids (`_app_cli.py:95-109`), so it already serves only the snapshot |
| `examples/time-tracker`, its Studio release, local and on Databricks | Runs a release exported elsewhere, so this repository cannot show its grants. Both READMEs must say that every action needs an `authorization`; on Databricks the roster must also hold the roles |
| `examples/permission-approval/databricks` | No change: it has its own pinned approver table |
| `prepared.create_app` hosts | No change: the caller passes the grant map, and an operation absent from it is refused |
| Other local hosts: the table-only bundle (`examples/time-tracker/time-tracker.umf.json`), a single `--prepared` command, the approval desk | No change: they do not build grants from `umf.actions`. Each has its own operation list, and the single command also checks the roles compiled into it |
| Workspace host probe (`scripts/workspace_host_build.py`) | No change: both its actions declare `roles` |
| Unit tests with a bare action, such as `{"id": "submit"}`, under `tests/local` | Those that invoke it need an `authorization`, for both the local and the Databricks host |

Grants live in the release's UMF source, so an operator cannot add them to a deployment. The
application owner declares `authorization` on each action and publishes a new release; the operator
prepares it again and updates the pinned digest. The preparation script and the start of
each host must name every action that would be refused, and the changelog must mark the change as
breaking.

**Order.** PR #82, then 1, 2, 3 and 4 in sequence, gives the first agent turn on Databricks, with the
application's records still on a fixture schema. 5, 6 and 8 depend only on 2 and can run in parallel.
7 can start as soon as UMF releases. It blocks the consumer's own records in production, so umf
PR 207 should move now.

### What ran on the dev workspace, 2026-12-15

Scratch resources named `batten-test-*`, all deleted afterwards. The worker was a stand-in for a
generated one, and one person signed in.

| # | Result |
| --- | --- |
| 1 | Passed: one command made all the store schemas as one identity; the App then opened new database connections as its own principal 62 minutes after it started |
| 2 | Passed: health, identity, stop and start. The audit rows written before the restart were unchanged and the new process added to them. SIGTERM cancelled a running agent turn and closed its stream. A turn that arrived at the instant of shutdown got a 500 and showed as `interrupted`, resumable, after the start |
| 3 | Passed: both scopes reported as granted; a governed read and write as the person, in an App |
| 4 | Passed after a fix: every turn had failed on a Claude endpoint (`parallel_tool_calls`). One model call and a streamed turn with a tool call, as the person; a follow that lasted past the proxy's 301-second limit with no event lost or repeated; two Apps on one database stood in for two instances |
| 5 | Partly run: named statement, write and a refusal by Unity Catalog, with one person whose grant was then removed. **Open: two people with different grants at once**, which needs a second person to sign in; pending by the owner's decision |
| 6 | Passed after a fix: the App's collector speaks gRPC only. Audit frames and spans arrived in scratch Unity Catalog tables and join by trace id |
| 8 | Passed after fixes to the printed job definitions and the entry point. A job and a schedule that Databricks fired ran as the service principal, each with its audit record |

Found and not changed: Tether checks access before it sends each event to a client that follows a
session, and each check is a row in the durable record. Following and replaying a few sessions for
half an hour wrote about 3,500. An idle follower writes none (measured on local PostgreSQL), so
polling less often would not reduce it.

### Access the owner must provide

A read-only check on 2026-12-14 found the dev workspace login valid, with two SQL warehouses and
chat and embedding endpoints ready. No App there uses user scopes yet. Before a run,
the operator checks for scratch projects left by earlier ones (`batten-test-stores-*`).

| Access | For | State |
| --- | --- | --- |
| Create Apps, Lakebase projects, jobs, a secret scope, and a scratch schema and volume, all named `batten-test-*` | All | Used in earlier runs |
| User authorization for Apps enabled, with scopes for SQL and model serving, and consent by the test people | 3, 4, 5 | Works; no administrator was needed |
| A second test person who can sign in, with different Unity Catalog grants | 5 | **Needed** |
| A service principal, `servicePrincipal.user` on it for the operator | 8 | Creating one is refused. An App's own principal served: whoever creates the App may grant themselves that role on it |
| `CAN QUERY` on one named chat endpoint for the test people and the App's principal, and a spend limit | 4 | Works for the operator; the limit was Batten's own budget |
| Permission to create telemetry tables in a scratch schema | 6 | Works |
| Create a workspace group and change its members | 2, if groups admit people | **Needed**; the login is not an administrator |
| Files API 3.0 preview | Conditional Volume writes only | Optional |

Lakebase there is reachable only from inside the workspace, so its checks run in a job or an App.

## 4. Decisions

### Decided by the owner, 2026-12-14

1. **Embedded applications may keep their own routes.** The provisioning identity migrates every
   schema before deploy, never at startup.
2. **No host-run schedule tick on Databricks.** Databricks Jobs is the only scheduler, as ADR-018
   says. Schedules that act for a person are deferred.
3. **Agent turns call the model as the person, with no fallback.** Scheduled work calls it as the
   application.
4. **Operations deny by default everywhere, now.** This covers the standalone and embedded
   Databricks hosts and the local prepared runner, with no grace release. Section 3 lists what existing deployments must change.

### Still open

5. **Is a login per person needed on Lakebase?** Recommended: not now. Keep UMF row policy under the
   application's principal. Test a person's forwarded token as a database login as a side probe in slice 3.
6. **What is the audit record on Databricks?** Recommended: an append-only table in `batten_store`,
   written before each effect; if it cannot be written, the effect does not happen. OTLP is a copy
   for the collector the operator names. A collector outage is counted and does not block calls.
7. **Who owns the UMF change?** Recommended: Erik LaBianca, who opened umf PR 207. Slice 7 waits for
   it to be rebased, merged and released.
