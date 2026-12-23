---
ddx:
  id: ADR-023
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: SD-037
      kind: derived_from
    - id: ADR-003
      kind: informed_by
    - id: ADR-017
      kind: informed_by
    - id: CONTRACT-003
      kind: informed_by
---

# ADR-023: Each host profile runs one locked, design-time module set

**Status**: Accepted

## Problem

The backend is Python only ([SD-037](../solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md)):
one Python process, importing modules only from a set chosen at design time. Compiled extension modules (`umf-core`, `umf-weft`, `psycopg`) are part of
that set; spawned interpreters are not. Before this record the Databricks host compared
the versions of about ten named distributions with the host descriptor. Transitive
packages, hashes and anything else installed were unchecked, and an App's
`requirements.txt` was written by hand.

## Decision

1. **One lock per host profile, in the repository.**
   `packages/batten-local/src/batten/hosting/locks/<profile>.json` holds the full
   transitive closure, each distribution with its version, the targets it is locked
   for, and the hashes of the wheels that install there. Only wheels are resolved.
   `databricks-apps` is resolved for Linux x86_64 with glibc 2.34 or later (`umf-core`
   publishes no older x86_64 wheel) and Python 3.11. `local` is resolved for macOS 14
   arm64 and the same Linux, Python 3.11.
   Batten's own three distributions are listed by name; their version is the one
   version of the release.
2. **The install file is generated from the lock.** `<profile>.txt` is a hash-checked
   requirements file. `python scripts/host_locks.py requirements databricks-apps
   --wheels DIR` adds the App's own wheels with their hashes.
3. **The cohort is the lock.** The host descriptor pins the lock file's digest. At
   start the Databricks host compares every installed distribution with the lock for
   its platform and refuses with `dependency_unapproved` on any difference: one
   missing, one extra, or one at another version. Wheel file hashes are checked when the
   install file is installed; at start the host compares names and versions.
4. **Changing the lock is a decision.** `scripts/host_locks.py check` resolves each
   profile again from the packages' metadata, constrained to `uv.lock`, and fails when
   the result differs from the committed lock, when the install file differs from the
   lock, or when no line below approves the lock's digest. A change to the lock adds
   its digest here or in a later decision record named by the lock's `decision`.
5. **Hooks import only what the lock marks.** A distribution's `hooks` field lists the
   modules a hook may import from it. A hook cannot add a dependency; one that needs a
   module waits for a lock change. The first set is `typing_extensions` alone.
6. **Truss is not in a host lock.** `umf-truss` brings `mini-racer`, an embedded V8
   engine, and Truss's provisioning runs `bun`. Both are JavaScript runtimes, barred
   from hosts (SD-037 rule 3). A host with the `truss` extra installed is refused at
   start, because Truss is not in its lock. The `truss` extra stays for development; graph data
   (`batten.data.graph/1`) and the Truss ontology backend do not run on a host until
   a provider without them exists.

## Approved locks

| Profile | Lock digest |
|---|---|
| `databricks-apps` | `sha256:c1d0298274c793c95855fb4a95434c46b089b47c73b373782a0c971c129c6b70` |
| `local` | `sha256:11bb8477a42d17000c2a35bdfd0cc28da6f430e30b05da7093feeb3502aa6df2` |

## Consequences

- Every App installs the same set, including `databricks-sdk` and `umf-access`, whether
  or not it binds Lakebase or tables. An App that also installs `batten-tether`, Truss,
  gRPC export or the presence extra is refused until a profile's lock includes it.
- The whole-set check sees everything on the interpreter's path. An image that
  preinstalls other distributions must start the host from an environment made from
  the install file alone.
- Batten's local package depends on `pgserver-pg18`, so the `databricks-apps` lock carries
  it (and `psutil`, `fasteners`, `platformdirs`) although that host uses Lakebase. SD-037
  leaves `pgserver` without a ruling.
- The local host does not check the lock at start; it runs in development
  environments that carry test tools.
