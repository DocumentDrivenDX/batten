---
ddx:
  id: ADR-024
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: ADR-023
      kind: derived_from
    - id: SD-037
      kind: informed_by
    - id: ADR-022
      kind: informed_by
---

# ADR-024: The Apps host runs Python 3.11, Batten's own packages and one declared application wheel

**Status**: Accepted (owner direction, 2026-12-24). It amends ADR-023: decisions 1 and 3
there are narrowed by decisions 1 to 4 here, and the approved lock digests are now listed
here.

## Problem

ADR-023 refuses to start a Databricks host unless every installed distribution is in the
`databricks-apps` lock. Two things an application that embeds the host needs are refused:

- `novirhyza-batten-tether`, Batten's agent binding (ADR-022), and Tether with it. Neither
  is in the lock.
- The application's own wheel. It is absent from the lock, and it is installed from a local
  file, which ADR-023 allows only for Batten's own distributions.

The owner's intent for the check: users cannot add arbitrary Python packages to a host.
An application fits the host's stack. It does not bring its own.

## Decision

1. **One Python for Apps: 3.11.** The `databricks-apps` lock, the host profile, the start
   check and the prepare and deploy path are defined only for CPython 3.11 on Linux x86_64
   with glibc 2.34 or later. That is the Apps managed environment (3.11.18, glibc 2.35, as
   ADR-023 measured). The host refuses any other interpreter minor version, because its
   target is not in the lock. An App installs from `requirements.txt`. It does not use the
   Apps uv project form to choose another Python. An application that does not install on
   3.11 is not deployed on this host.
2. **`novirhyza-batten-tether` is one of Batten's own distributions.** Both locks list it in
   `own`, at the release version. The `databricks-apps` lock is resolved with the
   `lakebase` and `serving` extras. It now also holds Tether, its web API, the `postgres` and
   `openai` extras and their closure: 17 distributions, among them `openai`,
   `pydantic-ai-slim`, `fastapi` and three with compiled extension modules (`jiter`,
   `regex`, `tiktoken`). No locked version moved. None of the 17 is an interpreter.
3. **Every wheel installed from a file is declared by its hash; one may be the
   application's.** `prepare_databricks_app.py --wheels DIR` writes
   `wheels: [{name, version, sha256}, ...]` into `application.umf.json` for every wheel in
   the App's `wheels/` directory: Batten's own four and at most one of the application's.
   The environment digest pins that document. At start the host refuses:
   - a distribution installed from a file (`direct_url.json`) that is not declared;
   - a declared distribution at another version, or whose archive hash in
     `direct_url.json` differs from the declared `sha256`. pip records that hash when it
     installs the line `./wheels/<file> --hash=sha256:...` that
     `host_locks.py requirements --wheels` writes (checked with pip 24.0);
   - more than one application wheel, or one with the name of a locked distribution.

   The application's distribution is admitted beside the lock at its declared version.
   Its dependencies must be in the lock: pip in hash-checking mode refuses one missing
   from the install file, and the host refuses one not in the lock.
4. **Every distribution installs only its own names, however pip found it.** The host
   reads each installed distribution's `RECORD`. pip writes the installed `RECORD` itself
   and lists every file it installed, so this does not trust the wheel's own `RECORD`.
   - A locked distribution may install only the top-level names its locked wheels hold.
     `host_locks.py` reads them from each locked wheel's zip directory on PyPI and writes
     them into the lock as `top`, so they are part of the approved digest. This covers a
     wheel that the App's `requirements.txt` takes from `--find-links` or another index:
     pip writes no `direct_url.json` for it, but its names still have to match the lock.
   - Batten's own distributions may install only under `batten/`.
   - The application's distribution may install only under its own import name. That is
     the distribution name with `-` as `_` (`example-app` is `example_app`), as a package
     or a single module. It may install nothing outside `site-packages`, and it may not be
     named `sitecustomize` or `usercustomize`.
   - Each may also install its own `.dist-info`, and the `__pycache__` of its own top-level
     modules. All but the application's may install console scripts into the
     environment's script directory.

   The host refuses any other top-level module, package or data file: a vendored
   `six.py`, a file of a locked distribution such as `fastapi/routing.py`, or a `.pth`
   file that is not a top-level name of the locked wheel. Setuptools'
   `distutils-precedence.pth` is one. For Batten's own distributions and the application's,
   it also refuses a top-level name that another distribution's `RECORD` lists. Together
   with the existing refusals (a distribution not in the lock, a top-level entry no
   `RECORD` owns), no distribution and no top-level module outside the lock and the
   declared wheels can be added.

   What names cannot tell apart is code changed or vendored inside a distribution's own
   names. There are three cases. Code inside the application's own package
   (`example_app/_vendor/...`) is the application's own reviewed code, approved through
   the environment digest. A locked wheel changed inside its own names and taken from
   another index is not seen at start. pip refuses it only when the install file carries
   the locked hashes, as the generated one does. Code inside `batten/` is likewise trusted as
   the Batten wheels the deployment declares by hash. The host cannot tell a Batten wheel
   built from a changed source from the release; that waits for Batten's wheels to be
   published and their hashes locked. The wheel adds no module that hooks may import.
5. **The installed environment is checked when the host starts, not when documents are
   read.** `load` checks the documents and that the host descriptor pins the lock's digest.
   `admit` loads them and then compares the installed distributions with the lock and the
   declared wheels. Everything that starts from a deployment calls `admit`: the App, an
   embedding application, jobs and operator commands. `prepare_databricks_app.py` calls
   only `load`, so it runs in a build environment that holds the `authoring` extra. Since
   ADR-023 that environment was refused.
6. **CI installs the Apps profile on Python 3.11.** The `check` job (Ubuntu x86_64, Python
   3.11) runs `scripts/apps_profile.py`. It builds Batten's four wheels and a fabricated
   application wheel, writes the install file, and installs it with pip into a fresh
   environment. It then runs the start check under `python -P`. The check must pass with
   every wheel declared. It must refuse without the application's declaration, with another
   hash, without Batten's declarations, and after reinstalling an application wheel that
   vendors `six.py`, one with a `.pth` file, a Batten wheel that also carries a `requests`
   package, an application wheel that overwrites a file of `fastapi`, and a wheel named
   `sniffio==1.3.1` that also carries `six.py`, installed with `--no-index --find-links`.

What this does not do: it does not hash the installed files at start (a file changed after
pip installed it, by something other than pip, is not seen). It does not use the Apps uv
form.
On the dev workspace on 2026-12-24, the uv form installed `pyproject.toml` and `uv.lock`
with uv 0.13.5 into `.venv`, on a CPython that uv downloaded (3.13.17 when asked). It added
no file outside a `RECORD`, and `-P` held. But uv wrote no hash into `direct_url.json`
(`"archive_info": {}`), so the declared hash could not be checked there.

## Approved locks

| Profile | Lock digest |
|---|---|
| `databricks-apps` | `sha256:c8a1a09b58104c84f1eea28653a1b489b5b6881930e642b3eb43112ae746b28e` |
| `local` | `sha256:c96e6a1f8d3da5636d490b9b7d8a3a08f38f2066b66dd8ab0d87bf6dd1365381` |

## Consequences

- Every App installs Tether and its closure, whether or not it runs agents, as it already
  installs `databricks-sdk`.
- The `local` lock gains `novirhyza-batten-tether` and Tether's base closure.
- An application that embeds the host deploys as follows. It supports Python 3.11. It keeps
  build-time packages (`authoring`) out of its wheel's dependencies, and it takes the lock's
  versions for its own dependencies. It ships `requirements.txt` from
  `host_locks.py requirements databricks-apps --wheels DIR`, runs `python -P -m <module>`,
  and passes `--wheels DIR` to the preparation.
- Application code, though not hooks, can import `openai` and call a model endpoint
  directly, without the `batten.model` alias. That was already possible with `httpx`.
- gRPC export, presence, Lintel and the MCP server are still in no host lock.
