---
ddx:
  id: ADR-025
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: ADR-024
      kind: derived_from
    - id: ADR-023
      kind: informed_by
---

# ADR-025: Operator commands run in a locked operator profile, never in the App's

**Status**: Accepted, 2026-12-24. The owner accepted this record as proposed on 2026-12-24. It amends ADR-024 decision 6: the operator commands check
their own profile, not the App's.

## Problem

ADR-024 checks the installed environment against the `databricks-apps` lock in everything
that starts from a deployment, operator commands included. A rehearsal of a consumer's
deployment on the dev workspace on 2026-12-24 passed the App's start check, store
provisioning and the approval of permissions, and then could not install its tables:

- `tables-prepare` needs the `authoring` extra (`umf-codegen`, `umf-weft`). The App's lock
  held neither then, so the command stopped with `umf-codegen 0.10.24 (locked absent), umf-weft
  ... (locked absent)`.
- `tables-migrate` needs `umf-migration-runtime`, which UMF publishes only as an asset of its
  GitHub release. It is not in the lock, and it cannot be declared: the one declared
  application wheel is the application's own. The command stops with
  `umf-migration-runtime 0.10.24 (locked absent), installed from a file that is not declared`.
- The App's lock has one target, Linux x86_64 with Python 3.11. On the operator's Mac every
  command stops with `darwin-arm64-py3.11 is not a locked target`. The `batten-databricks`
  script is refused too, because a console script puts its own folder on `sys.path`.

The only place these commands ran was a clean Linux x86_64 Python 3.11 environment holding
exactly the App's install file, which cannot hold the packages the table commands need.
Classic clusters cannot be created by the operator on the dev workspace, and serverless
environment version 2 (Python 3.11.10, x86_64) is the only compute there that matches.

Owner rules for the fix: the App's lock stays as strict as it is and an App installed by
Batten gets no additional dependency; one check path, no parallel code; execution belongs
to the host.

## Decision

1. **A second Databricks profile, `databricks-operator`.** Its lock,
   `hosting/locks/databricks-operator.json`, is resolved by `scripts/host_locks.py` like the
   others: `novirhyza-batten-local[authoring,lakebase,serving]`, constrained to `uv.lock`,
   wheels only, every wheel by hash and every locked wheel's `RECORD` digest. It is the
   `databricks-apps` set plus one distribution, `umf-migration-runtime` 0.10.24 (the App's
   lock carries `umf-codegen` and `umf-weft` itself, see below). No version of the App's set moves, because both are
   constrained to the same `uv.lock`.
   It is resolved for two targets: Linux x86_64 (glibc 2.34 or later) and macOS 14 or later
   on arm64, both CPython 3.11. That covers serverless environment version 2 and the
   operator's Mac. `pip` 24.0 and `setuptools` 79.0.1 are tooling, as in ADR-023, with only
   their PyPI `RECORD`s; the Apps image's changed `pip` is not admitted here.
2. **A wheel published only on a release is locked by the hash its release lists.**
   `umf-migration-runtime` is not on PyPI. `host_locks.py` names its release URL and
   SHA-256 (the line of the release's `SHA256SUMS`), downloads it, refuses another hash,
   checks that every dependency it declares is already in the lock (`psycopg`), and writes
   its entry with that hash and the digest of its `RECORD`, on every target. The install
   file lists it by name and hash like every other line; the operator gives pip the
   downloaded wheel with `--find-links`. Pip's hash check makes the source irrelevant, and
   pip writes no `direct_url.json` for it, so the start check treats it as any locked wheel.
3. **The operator's install file is generated from the lock, without the application.**
   `python scripts/host_locks.py requirements databricks-operator --wheels DIR` writes it:
   `--only-binary :all:`, `--require-hashes`, Batten's own wheels from `DIR` as
   `./wheels/<file>` lines with their hashes, then the lock. It leaves out every other wheel
   in `DIR`, so the same `wheels/` directory as the App's serves. The application's wheel is
   never installed in the operator's environment.
4. **The command chooses the profile, and the App never chooses the operator's.** The check
   is the one function of ADR-024 (`_lock.differences`), given the profile's lock:
   - `databricks-apps`: the App (`python -m batten.hosting.databricks BUNDLE DEPLOYMENT`),
     an embedding application (`embedded`), `job`, and `lakebase-probe`, which connects as
     the App does. Unchanged from ADR-024.
   - `databricks-operator`: `tables-prepare`, `tables-migrate`, `stores-migrate`,
     `job-definitions`, `platform`, `receipts-prune`, `audit-retention` (deletes audit rows older than a stated number of days, at least one, and records the deletion in a marker row), `person-release`, `permissions approve-release` and
     `--provision`.

   No setting, variable or document selects a profile; each entry point names its own. The
   App's lock does not hold `umf-migration-runtime`, so an App
   environment fails the operator check, and an operator environment fails the App's. An
   operator command therefore cannot run inside an App, and an App cannot start in an
   operator environment. The local bridge command `mcp-bridge` (SD-046) names no profile and may run in a
   person's own environment.
5. **Operator commands run as `python -P -m batten.hosting.databricks <command>`.** The `-P`
   rule of ADR-023 stays for both profiles. The refusal now names that command. The
   `batten-databricks` script stays for the local and development environments, where no
   lock is checked.
6. **`tables-prepare` stays an operator command.** It cannot move to release build time:
   its configuration names roles of the target database, one of which ends in that
   database's own number, so it is prepared per database. It reaches no database, so it
   runs on the operator's Mac.

## What each profile guarantees

**`databricks-apps`** (unchanged; ADR-024 decisions 3 to 5). If the App was built from the
declared install file: every installed distribution is a wheel of the App's lock, matched by
its `RECORD` digest, or one of the deployment's declared wheels (Batten's own four and at
most one of the application's), matched by archive hash; the App was built from the
declared install file, by its hash; every file under `site-packages` and every script
belongs to one of them; the interpreter was started with `-P`; the target is Linux x86_64
with Python 3.11. Nothing for authoring or applying migrations is installed.

**`databricks-operator`**. Every installed distribution is a wheel of the operator's lock,
matched by its `RECORD` digest, or one of Batten's own wheels the deployment declares,
matched by archive hash. The application's wheel is refused, declared or not. Every file
under `site-packages` and every script belongs to one of them; the interpreter was started
with `-P`; the target is Linux x86_64 or macOS arm64 with Python 3.11. Also checked, as for
every command: the deployment documents match the approved environment digest, and the
selected PostgreSQL resource is the deployment's.

Not checked by the operator profile:
- the App's declared install file. It describes how the App is built, not this
  environment;
- how the operator's environment was built. Nothing pins the operator's install file, and
  no platform builds it; the operator does, on a machine and in a job they control. The
  check finds a misconfigured environment (an extra package, a moved version, a changed
  file, a foreign path), not hostile code that ran before it, as ADR-023 decision 5 says;
- the machine itself. The operator's Mac holds the provisioning credential whatever the
  profile says.

## Approved locks

| Profile | Lock digest |
|---|---|
| `databricks-operator` | `sha256:a1da7a0ecdd10bc50080d58248c2aca69c5235c955d1e558322e3b13fc9f2478` |

The `databricks-operator` digest above adds a third target, Linux aarch64 (glibc 2.34 or later) with CPython 3.11, where serverless jobs also run, and both profiles' start checks admit it; the owner accepted this on 2026-12-25.

The `databricks-apps` and `local` digests are approved by ADR-024. All three locks carry `psycopg` and `psycopg-binary` 3.3.10, which `umf-truss` 0.3.0 requires.

The `databricks-apps` lock
carries `umf-codegen` 0.10.24 and `umf-weft` 0.4.59, because the App imports both itself:
`umf-codegen` at start, where the table head check calls `umf_codegen.verify_table_deployment`,
and `umf-weft` on each table call, where it compiles the declared operation. Without them an
App that serves tables stops at start. The owner accepted this on 2026-12-24 (ADR-023 records the lock).

The two packages can leave the App lock when UMF serves tables from results the operator
prepared: the operator compiles each operation and verifies the deployment with its own
`umf-codegen` and `umf-weft`, and the App reads those results at start and on each call without
importing either package. That is a change to UMF, not to Batten, and it is not built. Until it
ships, `umf-codegen` and `umf-weft` stay in the App lock.

## Consequences

- An operator keeps one environment for every database step, built from
  `databricks-operator.txt` with pip (uv writes no archive hash into `direct_url.json`, so
  Batten's own wheels would be refused): on a Mac, `python3.11 -m venv` and `pip install
  --find-links <folder of the runtime wheel> -r operator-requirements.txt`; on serverless
  environment version 2, the same file installed into a venv made without pip.
- `tables-prepare` runs on the operator's Mac. The commands that reach Lakebase still run
  inside the workspace, where the database is reachable, in a serverless job whose venv is
  the operator's install file.
- CI's `check` job runs `scripts/operator_profile.py` on Linux x86_64 with Python 3.11: it
  installs the operator's file with pip, runs `tables-prepare`, then `tables-migrate
  --install` with the released runtime and `--grant-batch` against a local PostgreSQL 18,
  and refuses the environment under the App's lock and with the application wheel
  installed. On 2026-12-24 it passed on macOS arm64 with Python 3.11 as well.
- A new UMF runtime release is a lock change: its URL and hash in `host_locks.py`, a new
  digest here or in a later record.
