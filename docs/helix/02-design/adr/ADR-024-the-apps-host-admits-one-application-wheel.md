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
there are narrowed by decisions 1 to 5 here, and the approved lock digests are now listed
here. Decision 6 is amended by
[ADR-025](ADR-025-operator-commands-run-in-a-locked-operator-profile.md): operator commands check
the `databricks-operator` lock, not this one.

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
     installs the line `./wheels/<file> --hash=sha256:...` of the install file
     (decision 4; checked with pip 24.0);
   - more than one application wheel, or one with the name of a locked distribution.

   The application's distribution is admitted beside the lock at its declared version.
   Its dependencies must be in the lock: pip in hash-checking mode refuses one missing
   from the install file, and the host refuses one not in the lock.
4. **The App installs exactly the declared install file.** `prepare_databricks_app.py`
   always writes the App's `requirements.txt` into the App source directory
   (`--app-source`, by default the deployment directory's parent), with the same generator
   as `host_locks.py requirements databricks-apps`. The file is `--only-binary :all:`,
   `--require-hashes`, then Batten's own distributions, then every distribution of the
   lock with every locked hash. With `--wheels`, which must be the source directory's
   `wheels/`, Batten's own and the application's wheel are lines `./wheels/<file>` with
   their hashes. Without it, Batten's own are pinned from PyPI at the version the
   preparation runs, each by its published wheel's hash. The preparation declares the
   file as `install: {path, sha256}`, the path relative to the deployment directory, and
   the environment digest pins it. At start the host refuses a deployment that declares
   no install file, and one whose file is missing or has another hash.

   pip installs from that file only archives whose hash it lists. So a wheel taken from
   another index or from `--find-links` with other content is refused, and so is a
   distribution the file does not list. An sdist cannot be resolved for a named
   requirement. So nothing installed from the declared file runs code at install time.

   **This holds only if the platform built the App from the declared file.** The
   platform installs whatever `requirements.txt` the deployed source holds. On the dev
   workspace on 2026-12-24, the Apps build ran `pip install -r requirements.txt` as the
   App's user, after `COPY --chown=app:app` of the source, with the App's client
   credentials in its environment. `--only-binary :all:` and `--require-hashes` in the
   file did not stop a local sdist line (`./sdist/x.tar.gz --hash=...`): pip built it,
   and its `setup.py` rewrote `requirements.txt` in the image the App then started from.
   Code that runs at install time from another file can therefore put the declared
   file back. It can also change anything a check at start reads, Batten's own files
   included. No check inside the App can detect that. The control is the deployment:
   deploy the prepared source unchanged. The start check catches every other file
   that ran no install-time code, and every hand edit. Enforcing that deployment is
   outside the App and not built: only the operator's identity holds `CAN_MANAGE` on the
   App, so only it can deploy; and the operator's deploy step compares the uploaded
   workspace source with the prepared folder, file by file, before it calls
   `apps deploy` (ROADMAP).
5. **Every installed file is a file of its distribution's wheel.** The checks below are
   defence in depth behind decision 4. They also cover an environment changed after pip
   ran, by anything other than code that hides itself at install time.
   - **Locked distributions are their locked wheels.** `host_locks.py` reads the `RECORD`
     of each locked wheel from PyPI and writes a digest of it into the lock as `records`,
     one per locked wheel, so they are part of the approved digest. It reads only the
     zip directory and that member, with range requests. At start the host digests each
     installed distribution's `RECORD` in the same way, and refuses a locked distribution
     whose digest is not one of its locked ones. The digest covers every file's path and
     hash. It leaves out what pip writes itself: bytecode, scripts outside
     `site-packages`, `RECORD`, `INSTALLER`, `REQUESTED` and `direct_url.json`. A
     locked wheel changed under its own names, or with any file its locked wheel does not
     hold, is therefore refused.
     One digest does not come from PyPI. The Apps image changes
     `pip/_vendor/certifi/cacert.pem` in the pip 24.0 it installs, so the
     `databricks-apps` profile also locks the digest of that installed `RECORD`, as seen
     on the dev workspace. `host_locks.py` names the command that prints it on an App. If
     an image update changes that file again, the host refuses to start until the lock
     is updated, as it already does for a new pip version.
   - **No `RECORD` can lie about a file.** At start the host hashes every file that any
     installed `RECORD` lists and compares it with the hash listed there. A file listed by
     two distributions is refused, so namespace siblings such as the six that share
     `opentelemetry/` cannot write each other's files.
   - **Outside `site-packages`, only entry-point scripts.** A `RECORD` entry of any
     distribution that resolves outside `site-packages` must be in the scripts directory
     and named for a `console_scripts` or `gui_scripts` entry point in that
     distribution's `entry_points.txt`, and that name may not be `python` or
     `python<version>`. A locked wheel's `entry_points.txt` is in its digest. So a wheel
     with `.data/scripts/python3` or `.data/data/...` is refused.
   - **Every file under `site-packages` is listed.** A file that no `RECORD` lists is
     refused. The one exception is `__pycache__/<name>.*.pyc` beside a listed
     `<name>.py`, which Python writes at run time. Its contents are not checked, so a
     forged one for a listed module whose bytecode pip did not list would load. Writing
     it takes code at install time or after start. Listed bytecode is admitted only
     beside its listed source.
   - **Batten's own and the application's distributions install only their own
     package.** Their `RECORD` is not in the lock. In `site-packages`, Batten's own may
     install files only under `batten/` and its `.dist-info`, and the application's only
     under its own import name, the distribution name with `-` as `_` (`example-app` is
     `example_app`, as a package or a single module), and its `.dist-info`. Outside it,
     both may install only their entry-point scripts, as above. It may not be
     named `sitecustomize` or `usercustomize`. A `.pth` file is refused for both, and so
     is a top-level name of theirs that another distribution's `RECORD` lists.

   **What is guaranteed.** If the App was built from the declared install file, every
   installed distribution is a locked wheel or a declared wheel, and every file under
   `site-packages` and every script is one of theirs. Not told apart: code inside the
   application's own package (`example_app/_vendor/...`), which is the application's own
   reviewed code; code inside `batten/` and Batten's entry-point scripts, trusted as the
   Batten wheels the deployment declares by hash until Batten's wheels are published and
   their `RECORD`s locked; a change after start; and the interpreter's own standard
   library. None of these adds a module that hooks may import.
6. **The installed environment is checked when the host starts, not when documents are
   read.** `load` checks the documents and that the host descriptor pins the lock's digest.
   `admit` loads them and then compares the installed distributions with the lock and the
   declared wheels. Everything that starts from a deployment calls `admit`: the App, an
   embedding application, jobs and operator commands. `prepare_databricks_app.py` calls
   only `load`, so it runs in a build environment that holds the `authoring` extra. Since
   ADR-023 that environment was refused.
7. **CI installs the Apps profile on Python 3.11.** The `check` job (Ubuntu x86_64, Python
   3.11) runs `scripts/apps_profile.py`. It builds Batten's four wheels and a fabricated
   application wheel, writes the install file, and installs it with pip into a fresh
   environment. It then runs the start check under `python -P`. The check must pass with
   every wheel and the install file declared. It must refuse with a changed install file,
   without the application's declaration, with another hash, without Batten's
   declarations, and after reinstalling an application wheel that
   vendors `six.py`, one with a `.pth` file, a Batten wheel that also carries a `requests`
   package, and an application wheel that overwrites a file of `fastapi`. Two published
   wheels are then repacked and installed with `--no-index --find-links`: `sniffio` with
   a changed `sniffio/_impl.py`, and an `opentelemetry-sdk` that also writes a file of
   `opentelemetry-api` and adds `opentelemetry/six.py`. Both must be refused. So must a
   repacked `sniffio` whose `.data/scripts/python3` replaces that interpreter name, and
   a sourceless `sniffio/evil.pyc` placed as install-time code would place it.

Hashing the environment at start reads every installed file. On the dev workspace, with the Apps profile, Batten's wheels and an application wheel installed, the start check took 4.2 s for 64 distributions, 14,071 files and 384 MB, with files hashed in threads. This is paid once per start, before the App serves. This does not use the Apps uv form.
On the dev workspace on 2026-12-24, the uv form installed `pyproject.toml` and `uv.lock`
with uv 0.13.5 into `.venv`, on a CPython that uv downloaded (3.13.17 when asked). It added
no file outside a `RECORD`, and `-P` held. But uv wrote no hash into `direct_url.json`
(`"archive_info": {}`), so the declared hash could not be checked there.

## Approved locks

| Profile | Lock digest |
|---|---|
| `databricks-apps` | `sha256:af2c8fc4b6e348554ee0979c63adf70c52bf79489441e4ea91a81bdf83808ef7` |
| `local` | `sha256:14cb818cfcba9dda21d63051b029a07d9fa69024909a81880914b1f188dbf13f` |

The `databricks-apps` digest is the one that adds `umf-codegen` 0.10.24 and `umf-weft` 0.4.59, which
the owner accepted on 2026-12-24 (ADR-025).

The `databricks-apps` digest above is the one that adds the Linux aarch64 (glibc 2.34 or later) CPython 3.11 wheels of every locked distribution, for serverless jobs that run on either Linux machine type; the App itself still runs on the Apps environment, Linux x86_64; the owner accepted this on 2026-12-25.

## Consequences

- Every App installs Tether and its closure, whether or not it runs agents, as it already
  installs `databricks-sdk`.
- The `local` lock gains `novirhyza-batten-tether` and Tether's base closure.
- An application that embeds the host deploys as follows. It supports Python 3.11. It keeps
  build-time packages (`authoring`) out of its wheel's dependencies, and it takes the lock's
  versions for its own dependencies. It passes `--wheels DIR` to the preparation (or
  nothing, to take Batten's released wheels from PyPI), ships the `requirements.txt` the
  preparation writes unchanged, and runs `python -P -m <module>`.
- Application code, though not hooks, can import `openai` and call a model endpoint
  directly, without the `batten.model` alias. That was already possible with `httpx`.
- gRPC export, presence, Lintel and the MCP server are still in no host lock.
