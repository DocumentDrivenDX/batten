# Decisions and their sources

Each section gives the default, the reason, and where Batten states it.

## 1. App shape

The shipped example is `examples/approval-desk`: UMF model in `model/approval.umf.json`, Python operations in `src/approval_desk/operations.py`, a CLI, and a TypeScript page in `web/`. Its README quickstart installs it as the wheel `novirhyza-batten-approval-desk`. An app is one wheel; the Apps host admits at most one ([ADR-024](../../../docs/helix/02-design/adr/ADR-024-the-apps-host-admits-one-application-wheel.md) decision 3). Changing the example is a repository change, not a new app, so state which one the user wants.

## 2. Local first

The local host runs on pgserver PostgreSQL 18 with loopback development identities, which are stubs ([README](../../../README.md)). `batten run BUNDLE` serves a bundle. This host does not check the lock ([ADR-023](../../../docs/helix/02-design/adr/ADR-023-host-module-locks.md) consequences), so a local pass does not prove the Databricks lock admits the app. To check, list the app wheel's `Requires-Dist` entries, including transitive ones, and confirm each is listed in `distributions` of `packages/batten-local/src/batten/hosting/locks/<profile>.json`, or in `own` for Batten's own packages at the release version, and that the locked version satisfies the `Requires-Dist` specifier ([ADR-024](../../../docs/helix/02-design/adr/ADR-024-the-apps-host-admits-one-application-wheel.md) decision 3). `scripts/apps_profile.py` installs a fabricated app wheel, so it tests the profile, not your app.

## 3. Host profile and lock

| Profile | Runs | Source |
|---|---|---|
| `databricks-apps` | The App, embedded host, jobs | ADR-024 |
| `databricks-apps-mcp` | An App that serves MCP | ADR-027 |
| `databricks-operator` | Operator commands such as `tables-prepare` and `audit-retention`; never inside the App | ADR-025 decision 4 |
| `local` | Local host, macOS 14 arm64 and Linux | ADR-023 decision 1 |

Python is 3.11 on Databricks. The `databricks-apps` and `databricks-operator` locks are resolved for Linux x86_64 and aarch64, and the operator lock also for macOS arm64. `scripts/host_locks.py check` fails when a locked distribution has no wheel for a target ([AGENTS.md](../../../AGENTS.md)). A dependency with compiled parts needs a wheel for each target.

Truss graph storage is not in any host lock ([ADR-023](../../../docs/helix/02-design/adr/ADR-023-host-module-locks.md) decision 8). Do not plan graph data on a host.

## 4. Data

Tables are UMF declarations compiled by `umf-codegen` ([ADR-016](../../../docs/helix/02-design/adr/ADR-016-local-approval-stack.md)). Capability state such as the permission ledger and audit lives in its own schema, `batten_store` ([ADR-021](../../../docs/helix/02-design/adr/ADR-021-capability-state-in-a-schema-of-its-own.md)). Local re-admission can add nullable fields or fields with a literal default; it refuses new tables and changed fields ([hosting-local](../../../docs/helix/guide/developer/hosting-local.md)). A model change that does more needs a migration, so decide the model before seeding data.

## 5. Authorization

Operations are denied by default. Every action must declare `authorization`: `roles`, `policy`, or nothing, and nothing means refused for everyone, jobs included ([hosting-local](../../../docs/helix/guide/developer/hosting-local.md), [hosting-identity](../../../docs/helix/guide/developer/hosting-identity.md)). Per-row decisions use entitlements ([CONTRACT-035](../../../docs/helix/02-design/contracts/CONTRACT-035-resource-entitlements.md)); the approval desk lets the `reviewers` group decide and refuses a decision on a stale revision.

## 6. Jobs

Locally a supervisor over a SQLite file runs jobs; on Databricks, Databricks Jobs fires the schedules ([ADR-018](../../../docs/helix/02-design/adr/ADR-018-jobs-use-the-platform-scheduler-where-there-is-one.md)). Runs are at-most-once: a run left `running` by a dead process is failed as `interrupted`, never re-run. Do not use OS cron. A job's `function` must be a declared operation, with the same authorization rule as any action ([jobs guide](../../../docs/helix/guide/developer/jobs.md)).

## 7. Workflows

[ADR-020](../../../docs/helix/02-design/adr/ADR-020-workflows-use-umf-workflow-declarations.md) is Proposed and design-only. It adopts `umf.workflow`, which covers automated sequences, waits and escalation, and does not cover human-started, role-gated transitions. No package in `packages/` imports `umf.workflow`. For a human approval flow, build it as the approval desk does: operations, roles, entitlements, revision checks. [ROADMAP.md](../../../ROADMAP.md) lists declarative coverage as not built.

## 8. UI

[ADR-015](../../../docs/helix/02-design/adr/ADR-015-typescript-app-ui-delivery.md): authored TypeScript over the public operations, no new frontend framework, no direct database access. Browser journeys need real browser tests; the CLI tests do not prove them. Bun builds the page at build time only ([ADR-016](../../../docs/helix/02-design/adr/ADR-016-local-approval-stack.md)).

## 9. Packaging

A `.bab` is a ZIP that pins an exact application release ([CONTRACT-015](../../../docs/helix/02-design/contracts/CONTRACT-015-local-app-bundle.md)). For Databricks, `scripts/prepare_databricks_app.py app.bab deployment identities.json ...` writes the deployment and the hash-checked `requirements.txt`, and `--wheels DIR` declares the app wheel ([ADR-024](../../../docs/helix/02-design/adr/ADR-024-the-apps-host-admits-one-application-wheel.md) decisions 3 and 4, [hosting-lakebase-own](../../../docs/helix/guide/developer/hosting-lakebase-own.md)). Deploy the prepared source unchanged. `.cache/approval-runtime` and `.cache/approval-wheels` are build output from `scripts/prepare_approval.py`; they are not a bundle.

## 10. Testing

Build and test locally behind the same interfaces the host uses: the local host, a local PostgreSQL 18, and stand-ins for workspace services. `tests/lakebase/lakebase_fake.py` is the one local database stand-in ([AGENTS.md](../../../AGENTS.md)); do not build a second. `batten.testing` carries `FakeWorkspace`, a fake workspace served over HTTPS ([README](../../../README.md)). It is built with each release and attached to the GitHub release, not on the package index, and the README says it is for tests on the Databricks host. SD-046 section 4 states the practice: stubs and local processes behind identical interfaces, so no slice needs a workspace sign-in to be verified ([SD-046](../../../docs/helix/02-design/solution-designs/SD-046-a-local-bridge-to-an-apps-mcp-server.md)).

Nothing there bars a workspace. Do not block on one; deploying to a dev workspace is a separate, later step, and the user decides when and which workspace.
