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
4. **Every installed file is a file of its distribution's wheel, however pip found it.**
   The App writes its own `requirements.txt`, so the host does not rely on how pip was
   told to install. It checks what is installed:
   - **Locked distributions are their locked wheels.** `host_locks.py` reads the `RECORD`
     of each locked wheel from PyPI and writes a digest of it into the lock as `records`,
     one per locked wheel, so they are part of the approved digest. It reads only the
     zip directory and that member, with range requests. At start the host digests each
     installed distribution's `RECORD` in the same way, and refuses a locked distribution
     whose digest is not one of its locked ones. The digest covers every file's path and
     hash. It leaves out only what pip writes itself: bytecode, console scripts, `RECORD`,
     `INSTALLER`, `REQUESTED` and `direct_url.json`. A locked wheel taken from
     `--find-links` or another index, changed under its own names or not, is therefore
     refused, and so is a `.pth` or any file its locked wheel does not hold.
     One digest does not come from PyPI. The Apps image changes
     `pip/_vendor/certifi/cacert.pem` in the pip 24.0 it installs, so the
     `databricks-apps` profile also locks the digest of that installed `RECORD`, as seen
     on the dev workspace. If an image update changes that file again, the host refuses
     to start until the lock is updated, as it already does for a new pip version.
   - **No `RECORD` can lie about a file.** At start the host hashes every file that any
     installed `RECORD` lists and compares it with the hash listed there. A file listed by
     two distributions is refused, so namespace siblings such as the six that share
     `opentelemetry/` cannot write each other's files. Every file under
     `site-packages` must be listed by some `RECORD`; the only exception is bytecode that
     Python writes at run time. Listed bytecode is admitted only beside its listed
     source.
   - **Batten's own and the application's distributions install only their own
     package.** Their `RECORD` is not in the lock. Batten's own may install files only
     under `batten/`, its `.dist-info` and its console scripts. The application's may
     install files only under its own import name, the distribution name with `-` as `_`
     (`example-app` is `example_app`, as a package or a single module), and its
     `.dist-info`. It may install nothing outside `site-packages`, and it may not be named
     `sitecustomize` or `usercustomize`. A `.pth` file is refused for both, and so is a
     top-level name of theirs that another distribution's `RECORD` lists.

   So no distribution, and no file, outside the locked wheels and the declared wheels can
   be installed. Two things are not told apart. Code inside the application's own package
   (`example_app/_vendor/...`) is the application's own reviewed code, approved through
   the environment digest. Code inside `batten/` is trusted as the Batten wheels the
   deployment declares by hash: the host cannot tell a Batten wheel built from changed
   source from the release until Batten's wheels are published and their `RECORD`s
   locked. Neither adds a module that hooks may import.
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
   package, and an application wheel that overwrites a file of `fastapi`. Two published
   wheels are then repacked and installed with `--no-index --find-links`: `sniffio` with
   a changed `sniffio/_impl.py`, and an `opentelemetry-sdk` that also writes a file of
   `opentelemetry-api` and adds `opentelemetry/six.py`. Both must be refused.

Hashing the environment at start reads every installed file. On the dev workspace, with the Apps profile, Batten's wheels and an application wheel installed, the start check took 4.2 s for 64 distributions, 14,071 files and 384 MB, with files hashed in threads. This is paid once per start, before the App serves. A file changed after start is not
seen, and neither is a change to the interpreter's own standard library. This does not use
the Apps uv form.
On the dev workspace on 2026-12-24, the uv form installed `pyproject.toml` and `uv.lock`
with uv 0.13.5 into `.venv`, on a CPython that uv downloaded (3.13.17 when asked). It added
no file outside a `RECORD`, and `-P` held. But uv wrote no hash into `direct_url.json`
(`"archive_info": {}`), so the declared hash could not be checked there.

## Approved locks

| Profile | Lock digest |
|---|---|
| `databricks-apps` | `sha256:89a63d9e001667b3a6bc159c2165391dc6220938cd20a6b64c1de4a5a967b2b1` |
| `local` | `sha256:fa9bf304c6ecc9cfc7b8743948064d519b5b6105df6785782be74eb8ffea03fc` |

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
