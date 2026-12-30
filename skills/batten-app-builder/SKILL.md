---
name: batten-app-builder
description: Guide a user building an application on Batten to the right decisions in the right order. Use when someone asks to build, scaffold, extend, host, deploy or package a Batten app, or asks which host profile, data store, identity, jobs, workflow or UI to use.
---

# Build an app on Batten

Read the repository before you ask anything. `README.md`, `AGENTS.md`, `ROADMAP.md` and `docs/SERVICES.md` answer most questions. Ask the user only the questions below that those files leave open, and offer the default with each question.

## Hard rules

1. The app fits the host's stack and adds no packages. Write one wheel at most; every dependency must already be in the host's lock ([ADR-024](../../docs/helix/02-design/adr/ADR-024-the-apps-host-admits-one-application-wheel.md) decisions 1 to 3).
2. Each host runs one hash-pinned lock profile on Python 3.11. The Databricks host refuses to start on any difference ([ADR-023](../../docs/helix/02-design/adr/ADR-023-host-module-locks.md) decision 3). Do not edit a lock to suit the app; a lock change needs a decision record ([ADR-023](../../docs/helix/02-design/adr/ADR-023-host-module-locks.md) decision 6).
3. A host is one Python process. No Node, browser or second server runs beside it ([SD-037](../../docs/helix/02-design/solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md) rules 1 to 8). Hooks are Python. TypeScript runs in the browser only.
4. Build and test locally behind identical interfaces: the local host, a local PostgreSQL, and stand-ins for workspace services ([SD-046](../../docs/helix/02-design/solution-designs/SD-046-a-local-bridge-to-an-apps-mcp-server.md) section 4, [AGENTS.md](../../AGENTS.md)). Never block development on a workspace run or sign-in. Deploying to a dev workspace is a later, separate step, and the user decides when.
5. Use fabricated data and no credentials ([AGENTS.md](../../AGENTS.md)). Describe only what [ROADMAP.md](../../ROADMAP.md) does not list as unbuilt.

## Decisions, in order

Ask in this order. Skip a question the repository or the user already answered. Ask decisions 1, 2, 3, 5 and 7; for 4, 6, 8 and 9 use the default unless the user says otherwise. A user may want local only: then skip 3.

| # | Decision | Default | Read |
|---|---|---|---|
| 1 | What the app is: a new app (own wheel and `.bab`) or a change to the approval desk example | New app, modelled on `examples/approval-desk` | [example guide](../../docs/helix/guide/developer/example-approval-desk.md) |
| 2 | Where it runs first | Local host | [Host a bundle locally](../../docs/helix/guide/developer/hosting-local.md) |
| 3 | Where it deploys | Databricks App on the `databricks-apps` profile; add `--profile databricks-apps-mcp` only if it serves MCP | [ADR-024](../../docs/helix/02-design/adr/ADR-024-the-apps-host-admits-one-application-wheel.md), [ADR-027](../../docs/helix/02-design/adr/ADR-027-an-app-that-serves-mcp-runs-in-its-own-locked-profile.md), [Host on Databricks](../../docs/helix/guide/developer/hosting-databricks.md) |
| 4 | Data | UMF tables on PostgreSQL 18; Lakebase when deployed | [Lakebase](../../docs/helix/guide/developer/hosting-lakebase.md) |
| 5 | Who may do what | Declare `roles` on every action | [Who may call an action](../../docs/helix/guide/developer/hosting-local.md), [Identity](../../docs/helix/guide/developer/hosting-identity.md) |
| 6 | Scheduled or background work | `batten.jobs` | [ADR-018](../../docs/helix/02-design/adr/ADR-018-jobs-use-the-platform-scheduler-where-there-is-one.md), [Jobs](../../docs/helix/guide/developer/jobs.md) |
| 7 | Multi-step approval or case flow | Operations with roles and entitlements, not a workflow engine | [ADR-020](../../docs/helix/02-design/adr/ADR-020-workflows-use-umf-workflow-declarations.md) |
| 8 | User interface | Authored TypeScript page over the public operations | [ADR-015](../../docs/helix/02-design/adr/ADR-015-typescript-app-ui-delivery.md) |
| 9 | Packaging | One app wheel plus a `.bab` bundle | [CONTRACT-015](../../docs/helix/02-design/contracts/CONTRACT-015-local-app-bundle.md), [Lakebase own](../../docs/helix/guide/developer/hosting-lakebase-own.md) |

Details and the reason for each default are in [decisions.md](references/decisions.md). The failures seen in a real build session are in [failure-modes.md](references/failure-modes.md).

## Before you write code

1. Confirm the target: a CLI command, a web page, or both. Say which one you are building and which already exists.
2. Check `ROADMAP.md` for anything the app depends on. If it is listed, tell the user it is not built.
3. Give every action a declared `authorization`; an action with none is refused for everyone ([hosting-local](../../docs/helix/guide/developer/hosting-local.md)). A changing operation needs a replay key: `key=<UUID>` from your own routes, `--key` from the CLI; the same key returns the first result ([hosting-databricks](../../docs/helix/guide/developer/hosting-databricks.md), "Your own routes").
4. Frame the app in `docs/helix/` with HELIX only if the user asked for governed artifacts.

## Before you report done

Run what the repository documents: `uv run python scripts/check.py`, then the app's own tests. Report any failure with its output and say whether it also fails on `main`. Run integration and browser tests only on macOS or Linux with PostgreSQL on a Unix socket ([AGENTS.md](../../AGENTS.md)).
