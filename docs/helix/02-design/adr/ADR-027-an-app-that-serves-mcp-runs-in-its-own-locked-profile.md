---
ddx:
  id: ADR-027
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: ADR-024
      kind: derived_from
    - id: ADR-025
      kind: informed_by
    - id: CONTRACT-039
      kind: informed_by
---

# ADR-027: An App that serves MCP runs in its own locked profile

**Status**: Accepted (owner direction, 2026-12-24). It amends ADR-024 decisions 3 and 6: a
deployment pins one of two App locks, and the `databricks-apps` lock does not change.

## Problem

An application on a Databricks App serves its declared operations as MCP tools to an outside
agent ([CONTRACT-039](../contracts/CONTRACT-039-mcp-server.md), the `/mcp` route). `batten.mcp`
and the official MCP SDK are in no host lock, so the start check refuses an App that installs
them. Adding them to `databricks-apps` would give every App ten more distributions whether or
not it serves MCP, which the owner ruled out: an App installed by Batten gets no additional
dependency.

## Decision

1. **A second App profile, `databricks-apps-mcp`.** Its lock is resolved like the others,
   constrained to `uv.lock`, wheels only, every wheel by hash and every locked wheel's `RECORD`
   digest: `novirhyza-batten-local[lakebase,mcp,serving]` and the same `authoring` picks as `databricks-apps`, for Linux x86_64 and
   aarch64 (glibc 2.34 or later) and Python 3.11, as `databricks-apps` is, with the same seeded `pip` digest as
   `databricks-apps`. It is the `databricks-apps` set plus `novirhyza-batten-mcp` as one of
   Batten's own distributions and ten distributions: `mcp` 2.4.0, `mcp-types` 2.4.0,
   `jsonschema` 4.26.0, `jsonschema-specifications` 2025.9.1, `referencing` 0.37.0,
   `attrs` 26.1.0, `pyjwt` 2.15.1, `python-multipart` 0.0.37, `sse-starlette` 4.0.1 and
   `rpds-py` 2026.9.1. All are wheels. Only `rpds-py` has a compiled extension module (Rust).
   Licenses are MIT, BSD-3-Clause and Apache-2.0 (`python-multipart`). No locked version of the
   App's set moves. It adds no interpreter, Node or browser, and no second web server: `uvicorn`
   and `starlette` are already in `databricks-apps` through Tether's web API.
2. **The `databricks-apps` lock, its install file and its digest do not change.** `own` is
   per profile: Batten's own four distributions in `databricks-apps`, the same four and
   `novirhyza-batten-mcp` in `databricks-apps-mcp`. An App built under `databricks-apps` that
   installs the MCP server is refused at start, as before.
3. **The deployment chooses the profile, and only by a pinned document.** The host descriptor's
   `cohort` pins the lock's digest as `batten.lock/<profile>`; the preparation writes the
   cohort of the profile it is given (`prepare_databricks_app.py --profile
   databricks-apps-mcp`, default `databricks-apps`) and writes the install file of that lock.
   `load` accepts the cohort of either App lock and records which; `admit` checks the
   installed environment against that one, with every ADR-024 check (install file, declared
   wheels, `RECORD` digests, import path) unchanged. The environment digest pins the
   descriptor, so nothing the App runs chooses its profile. Operator commands still name
   `databricks-operator` themselves (ADR-025). An operator environment and an App
   environment fail each other's check.
4. **Batten's wheels are five in this profile.** `--wheels DIR` declares the five of them and
   at most one of the application's; the declared-wheel rules of ADR-024 decision 3 apply to
   them as to the four.
5. **CI installs the profile on Python 3.11.** `scripts/apps_mcp_profile.py` builds Batten's
   five wheels and a fabricated application wheel, installs the profile's install file with
   pip, passes the start check under `python -P`, and then lists and calls a declared
   operation as an MCP tool through the SDK client from that environment. The same environment
   is refused under the `databricks-apps` lock, and without the application's declaration.
6. **Not part of this record.** The `/mcp` route in the Databricks host and the local bridge
   that relays stdio to it are not built; this record admits the packages an App needs to
   serve them. The local host serves MCP over stdio from an extra that no host lock holds,
   as `tether` and `lintel` are.

7. **Its install file is not tracked.** The repository holds the lock, not a copy of the
   install file derived from it: `host_locks.py requirements databricks-apps-mcp` and
   `prepare_databricks_app.py --profile databricks-apps-mcp` produce it, and `host_locks.py check`
   compares the lock with the packages' metadata and the decision record as for the others. The
   copy would keep the tracked data files over the repository's size limit.

## Approved locks

| Profile | Lock digest |
|---|---|
| `databricks-apps-mcp` | `sha256:946aa8de6177878f73cbe930f3a98425d429ced9d6fb5129e17df3b6d80e022c` |

The `databricks-apps`, `databricks-operator` and `local` locks do not change; ADR-024 and
ADR-025 approve them.

## Consequences

- An App that serves MCP is prepared with `--profile databricks-apps-mcp` and installs
  `requirements.txt` as written; one that does not is unchanged.
- A change of the MCP SDK version moves this lock and needs a new digest here or in a later
  record, as any lock change does.
- Two App profiles exist; a library change that touches both moves two locks.
