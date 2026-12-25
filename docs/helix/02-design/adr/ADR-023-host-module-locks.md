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

**Status**: Accepted. Amended by [ADR-024](ADR-024-the-apps-host-admits-one-application-wheel.md):
`novirhyza-batten-tether` is one of Batten's own distributions, an App may declare one wheel
of its own, the installed environment is checked at host start, and the approved digests are
listed there.

## Problem

The backend is Python only ([SD-037](../solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md)):
one Python process, importing modules only from a set chosen at design time. Compiled
extension modules (`umf-core`, `umf-weft`, `psycopg`) are part of that set; spawned
interpreters are not. Before this record the Databricks host compared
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
   missing, one extra, or one at another version. It also refuses a distribution other
   than Batten's own that was installed from a direct URL or a local file
   (`direct_url.json`).
4. **The installer is locked as tooling.** The Apps runtime builds its own virtual
   environment for an App and seeds it with `pip` and `setuptools` (measured on the dev
   workspace on 2026-12-23: Python 3.11.18, glibc 2.35, x86_64; the environment held
   `pip` 24.0 and `setuptools` 79.0.1 and no other distribution, and the system
   site-packages are not on the path). Both are in each lock at those versions with
   their hashes, marked `tooling`. A tooling entry may be absent, as in an environment
   made without a seed, but if present it must be the locked version. No hook may
   import a tooling module. A host-owned site directory would not narrow anything,
   since the seeded installer lives in the same directory, and building a second
   environment at start would install at start.
5. **What start checks, and what it leaves open.** Start compares names and versions.
   Wheel hashes are checked only when the install file is installed with hash checking
   (pip turns it on because every line carries a hash). Two cases pass start unchecked:
   a distribution at the locked version that was already installed (pip treats it as
   satisfied and does not hash it; in an App that is only the seeded tooling), and a
   same-version distribution placed in the environment by other means than pip with no
   `direct_url.json`.
   **Start also checks the import path.** The check above compares distributions, which
   a file that has the name of a locked module does not change. The host is started with
   `python -P` (safe path), so neither the working directory nor the script's directory
   is on `sys.path`; the Apps runtime passes the flag from the `command` of `app.yaml`
   (measured on the dev workspace on 2026-12-23: `sys.flags.safe_path` true, and
   `sys.path` the base interpreter's standard library and the environment's
   `site-packages` only, with `PYTHONPATH` unset and the user site off). Start refuses
   when:
   - the interpreter was not started with `-P`;
   - any `sys.path` entry is other than the base interpreter's standard library
     (directory, `lib-dynload`, zip) or the environment's `site-packages`, whether it came
     from the working directory, `PYTHONPATH`, the user site or a `.pth` line, which
     also keeps a `sitecustomize` or `usercustomize` out of any other directory;
   - an entry in `site-packages` (a file, such as a `.pth` or `sitecustomize.py`, or a
     directory) is listed in no installed distribution's `RECORD` (compared at the top level
     only, so a file added inside a distribution's own directory is not seen), `__pycache__`
     aside;
   - a top-level module or package of a locked distribution resolves outside the
     directory that distribution was installed in, or cannot be located, or the
     distribution has no `RECORD`;
   - a distribution is installed twice (two versions, or two copies of one version).

   What this cannot see: start runs after `.pth` files and `sitecustomize` have run and
   after the host's own imports, so it detects a misconfigured environment and not
   hostile code already inside it, which can spoof a module's `__spec__` or patch the
   finder. A file that a distribution's `RECORD` lists is trusted as that distribution's.
   The seeded `setuptools` is one such case: its `distutils-precedence.pth` runs setuptools
   code at the start of every process in the environment, including spawned ones.
6. **Changing the lock is a decision.** `scripts/host_locks.py check` resolves each
   profile again from the packages' metadata, constrained to `uv.lock`, and fails when
   the result differs from the committed lock, when the install file differs from the
   lock, or when no line below approves the lock's digest. A change to the lock adds
   its digest here, or in a later decision record whose ID the committed lock's
   `decision` names; the check keeps that name. The repository has no CODEOWNERS, so
   the gate is the review of the decision record in the pull request that changes the
   lock.
7. **The lock marks what hooks may import; nothing enforces it yet.** A distribution's
   `hooks` field lists the modules the hook import gate is to allow from it. The gate is
   not built, so today a hook can import anything in the process. When it is built, a
   hook cannot add a dependency; one that needs a module waits for a lock change. The
   first set is `typing_extensions` alone.
8. **Truss is not in a host lock.** `umf-truss` 0.3.0 no longer depends on `mini-racer`
   (no embedded V8 engine in the closure), but its provisioning and catalog preparation
   still run `bun`, a JavaScript runtime barred from hosts (SD-037 rule 3). A host with the
   `truss` extra installed is refused at start, because Truss is not in its lock. The `truss`
   extra stays for development; graph data (`batten.data.graph/1`) and the Truss ontology
   backend do not run on a host until a provider without Bun exists. Truss 0.3.0 admits
   only psycopg 3.3.10 with libpq 180007, so every host lock carries `psycopg` and `psycopg-binary`
   3.3.10 (digests in ADR-024 and ADR-025, 2026-12-24).

## Approved locks

The digests approved by this record were superseded by ADR-024, which the committed locks
name.

| Profile | Lock digest |
|---|---|
| `databricks-apps` | `sha256:6dde1d4c9927f81cc9d44aa0316cf98dc3176e19484e89072fcfc11edaa35e18` |
| `local` | `sha256:c1c6a6b29166a218e0b68b92f3f8a0316a637689070286500a051a96b8f30854` |

## Consequences

- Every App installs the same set, including `databricks-sdk`, `umf-access`,
  `umf-codegen` and `umf-weft`, whether or not it binds Lakebase or tables. Serving
  tables imports all four UMF distributions: the table head check imports
  `umf_codegen` at start (without it the host dies with `ModuleNotFoundError`), and
  every table call needs `weft`, the logical compiler (without it each call returns
  `provider_unconfirmed`). A package added by hand is refused by the lock, so the
  roots of `databricks-apps` pick `umf-codegen` and `umf-weft` from the `authoring` extra
  with `umf-access`; a test checks that the lock carries each of them.
- The start head check runs a child process. `umf_access.lifecycle.head` calls
  `umf_codegen.verify_table_deployment`, which runs umf-core's bundled `umf/_bin/umf`
  executable through `subprocess.Popen` (`umf_codegen._native._run_cli`, twice:
  `codegen --capabilities`, then `codegen verify-deployment`). Every App that serves
  tables therefore starts a native child process, a known deviation from SD-037 rule 1
  (one Python process; the executable is not an interpreter). It stays until UMF has an
  in-process head check, and SD-037 section 7 lists it as open.
- An App that also installs `batten-tether`, Truss,
  gRPC export or the presence extra is refused until a profile's lock includes it.
- The whole-set check sees everything on the interpreter's path. On the dev workspace an
  App deployed with the generated `requirements.txt` passed it on the lock before
  `umf-codegen` and `umf-weft` were added (45 distributions: the 40 locked, Batten's three,
  `pip` and `setuptools`; the lock now holds 42 besides tooling), and the same App with one more
  package in `requirements.txt` was refused with `dependency_unapproved: ... six 1.17.0
  (locked absent)`. An image that changes its seeded installer needs a lock change.
- Batten's local package depends on `pgserver-pg18`, so the `databricks-apps` lock carries
  it (and `psutil`, `fasteners`, `platformdirs`) although that host uses Lakebase. SD-037
  leaves `pgserver` without a ruling.
- The local host does not check the lock at start; it runs in development
  environments that carry test tools.
