---
ddx:
  id: SD-037
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-040
      kind: informed_by
    - id: ADR-017
      kind: informed_by
    - id: ADR-019
      kind: informed_by
    - id: SD-007
      kind: informed_by
---

# SD-037: Python-only backend with a locked module set

**Status**: Accepted. This is the owner's decision and it is final. It is a decision record:
it changes no code. The code it rules out is still in the tree and is listed in §4 as
transitional. Nothing in §5 is built.

Where this record and an older document disagree, this record governs. §6 lists the
documents edited with it and the ones that still need an edit.

## 1. The rule

1. **A Batten host is one Python process.** This holds for every host: the local host, the
   Databricks hosts and their jobs.
2. **No Node process runs on any host.** That means no prepared worker (`worker.mjs`), no
   TypeScript hook runtime (`batten.nodehook`) and no pinned Node interpreter.
3. **A host starts no interpreter of another language**, as a child process or embedded in
   the Python process.
4. **A host imports modules only from a locked set.** The set is the closure of PyPI
   distributions chosen once at design time, with a hash for each file. It is reviewed, and
   it changes only by a decision record. Nothing adds to it at start or at run time.
5. **Compiled extension modules are allowed** when they are in the locked set and are
   imported into the Python process. The Rust wheels `umf-core` and `umf-weft`, `psycopg`
   and pydantic's core are examples. The rule bars interpreters, not native code.
6. **Browser JavaScript stays.** Authoring runs in the browser, and a host serves an
   application's page files as static assets. The repository's build and test tools (Bun,
   and Node in CI for the browser tests) are not hosts and are not affected.

### Addendum: no out-of-process secondary runtimes (owner decision)

The owner has ruled that Node on the server is a non-starter, and rules the same of every
other secondary runtime beside a host:

7. **Hooks are Python, in the host's process,** and they interface with the rest of the
   stack only through the scope-bound context the host gives them: declared operations,
   authorization, entitlements, the permission ledger, audit and limits. A hook is not a
   second entry point into the platform. The import allow-list of §5 is not built; until it
   is, review of the operator's own deploy source is the containment.
8. **A host runs no secondary runtime or application server process beside itself, on any
   host.** An application's own server runs nowhere beside its host: SD-023 is withdrawn
   with its build (#168), whose companion process has no supervision contract and whose
   egress sits outside every hook. This rules no more than rules 1–3 already did about the
   operator tooling §7 leaves open (`pgserver`, the `databricks` command line, the bundled
   `umf` executable, `batten.tether`). Any future mechanism that gives application code
   its own process goes through the proposed `batten.workers` (transport, signed authority
   envelope, process supervision and limits, see `ROADMAP.md`) and a decision record that
   accepts a design in that slot first. The §4 exception for the transitional Node code
   stands as it was; the addendum neither widens nor narrows it.

## 2. Rulings

| Subject | Ruling |
| --- | --- |
| Headless Chromium (`batten.chromium`, ADR-019) | Barred from hosts. No host starts a browser process. |
| `mini-racer`, an embedded V8 engine | Barred from hosts. `umf-truss` 0.3.0 dropped it, so it is no longer in `uv.lock`. Truss stays the graph provider (ADR-017). |
| Pinned executables (CONTRACT-040) | Not planned for hosts. No host builds a binding today, and none is to be built. |
| Compiled extension modules | Allowed, as in rule 5. |

`umf-truss` 0.3.0 still runs `bun` to prepare its catalog, so a host installed with the
`truss` extra still does not meet rule 3. That gap is known and is recorded here; the `truss`
extra stays out of every host lock (ADR-023 rule 8).

How an application gets a rendered page without a browser on the host is not decided
here. An outside rendering service reached through egress is the option the reports name.

## 3. Hooks and applications

- **Hooks are Python.** The operator installs them as reviewed code and the deployment
  names them by operation, as both hosts do today. A hook runs in the host's process with
  the host's authority, so review is the control, and its reach into the platform is only
  the call's scoped context (addendum rule 7); the import allow-list that would narrow it
  further is not built (§5). Hooks should be few and small.
- **A release never carries hook code that a host runs.** A deployed host never takes hook
  code from a bundle.
- **A generated hook is a proposal.** Its source is inert until people who did not write it
  approve those exact bytes through the permission ledger (CONTRACT-027). The contract for
  that is not written yet. Until it is, generated hook source reaches a host only as a
  reviewed change to the operator's own deploy source.
- **A hook cannot add a dependency.** It imports from the locked set, and a new module
  waits for a change to the set.
- **A studio app is a declarative UMF document.** The host interprets it. Nothing the
  studio generates for an app is code, except a hook proposal as above.

## 4. Interim

- **The Node 25 gate stays on `main`.** PR 239 put the prepared worker under Node's
  permission model, and the Databricks host passes no opt-in for an older Node. Do not
  weaken either. Until the worker is removed, the gate is the only containment it has.
- **The deployed studio stays on the Batten commit it vendors, from before PR 239,** until
  the Node-free path exists. No newer Batten is deployed for it in the meantime.
- **Transitional code.** The prepared worker classes, the four `umf.app.*-postgres`
  profiles, `batten.nodehook`, bundled `.mjs` hooks and `--allow-ungated-network` still
  ship and still run on the local host, and the prepared worker also runs on the
  Databricks host. They get fixes only, no new features, and they
  are removed when the Node-free path serves a studio document.
- **SD-007 is withdrawn whole,** slice 1 included.

## 5. What is not built

1. **The lock** is built by [ADR-023](../adr/ADR-023-host-module-locks.md): one lock per
   host profile with the hash of each wheel file, the install file generated from it, the
   Databricks host's start check over every installed distribution (refused with
   `dependency_unapproved`), and a CI check that fails when metadata and the lock disagree
   or a lock change has no decision record. Not built: the same start check on the local
   host. File hashes are checked when the install file is installed; at start the host
   compares names and versions.
2. **The import allow-list for hooks**: which standard-library modules, Batten public
   names and locked modules a hook may import.
3. **The Node-free path for a studio document.** Batten serves UMF tables on both hosts
   with no worker today. The studio's own vocabulary (derived values, access, steps,
   checks, connections, the per-person snapshot) is defined only by the studio's
   JavaScript and has no host implementation in Python or Rust.
4. **Removal** of the transitional code in §4, and of `batten.chromium` from hosts.
5. **The contract for generated hooks** under the permission ledger.

## 6. Documents

Edited with this record:

- SD-007, CONTRACT-015, CONTRACT-040, `ROADMAP.md` and the hosting guide.
- CONTRACT-003, FEAT-002, ADR-009 and the concerns list: hooks are Python, and TypeScript
  is for controls in the browser.
- SD-002: SD-007's amendment for TypeScript modules in a release is withdrawn.
- SD-006: its profiles are retired with the worker.
- ADR-019 and the headless browser guide, for the Chromium ruling.
- The `typescript-hooks` and `pinned-executables` entries in `docs/services.json`, and
  the pinned executables, jobs and identity directory guides.

Still to be brought in line, by their authors: the open designs that assume a worker or
hook code in a release — one host serving many draft apps, and UMF validation a hook can
call. Two are settled by the addendum above: #168 (an application's own server as a
companion) is to be closed, not rebuilt, and the reads of #106 (reads a TypeScript hook
answers) keep their semantics but move to operator-installed Python hooks under §3 — the
deployment names the hook and the release carries no hook code — with no new read behavior
landing on the transitional `.mjs` hooks.

## 7. Open questions

1. The `databricks` command line, which the platform assets provider runs as a child
   process. It is operator tooling and not an interpreter, and it has no ruling.
2. PostgreSQL through `pgserver` on the local host: a database server started from a
   locked wheel. It has no ruling either.
3. Whether the agent package (`batten.tether`) starts a child process has not been
   checked.
4. The table head check at start runs umf-core's bundled `umf` executable as a child
   process (`umf_codegen._native`), which rule 1 does not allow for. It has no ruling
   (ADR-023).
5. Whether `batten.executables` and `batten.pinned` are removed or kept as unbound
   library code.
