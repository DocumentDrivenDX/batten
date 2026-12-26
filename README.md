# Batten

Batten is a small Python application SDK from [Novirhyza](https://documentdrivendx.github.io/novirhyza/). You declare tables and
operations once; Batten hosts them behind a public operation API with identity,
audit capture, bounded concurrency and an ASGI transport, on top of UMF and Weft
tables stored in PostgreSQL 18.

**Status: alpha (0.1.0a6).** What CI tests today, on Linux: the host runtime, the ASGI
registry and operation endpoints, the local object store and the UMF table provider
(compiling the approval model with released `umf-codegen`) on Python 3.11, the
Databricks Apps default, and the example approval desk end to end on a real pgserver
PostgreSQL 18 cluster with Playwright browser scenarios on Python 3.13. Python 3.12
is permitted by the package metadata but is not tested in CI.

Batten ships **standalone** for now. The runtime needs pgserver and the PostgreSQL drivers; compiling an application needs UMF and Weft (the `authoring` extra of `novirhyza-batten-local`). An Arras
ontology adapter ships behind a port but has not run against a live Arras. Graph data on
Truss (`batten.truss.graph`, the `truss` extra of `novirhyza-batten-local`) has run against a
local PostgreSQL 18 and, with an operator setting that accepts Lakebase's platform grant roles,
against Lakebase (see the [roadmap](ROADMAP.md)). An optional Lintel GraphQL
exposure ships as `novirhyza-batten-lintel` (the `lintel` extra of `novirhyza-batten-local` selects it). With that extra installed, the approval desk serves `list`, `get`, `submit`, `edit` and `decide` at `/apps/approval-desk/api/graphql`. Its read-only page uses generated queries. A prepared API document and a client for changes are still to build; see the [roadmap](ROADMAP.md) and
[the adapter README](packages/batten-lintel/README.md).

Beyond the operation host, the SDK ships capabilities an application declares and the
operator binds: secrets, network egress, scheduled jobs and background runs, notifications,
messaging, realtime channels, graph data, governed data, vector search, AI models, platform
assets, service binding and a persistent permission ledger. Each has a provider for the local
host and a list of known gaps; several have not run against a real workspace or service. The
headless browser client is built but nothing can render until an operator supplies a sandbox.
[docs/SERVICES.md](docs/SERVICES.md) and the
[microsite's Services page](https://documentdrivendx.github.io/batten/services.html) list every
service, its status and its gaps, generated from [docs/services.json](docs/services.json).
Local identities are loopback development stubs, not production authentication.

## Install and run the example

Needs Python 3.11 to 3.13 on Linux or macOS arm64.

<!-- quickstart -->
```sh
python -m venv .venv
. .venv/bin/activate
pip install --pre novirhyza-batten-approval-desk
batten-approval init
batten-approval call --actor alex --operation list
batten-approval serve
```
<!-- /quickstart -->

`init` creates a fabricated local PostgreSQL 18 cluster in `.local/approval`;
`call` runs one operation as Alex; `serve` starts the app. Open
<http://127.0.0.1:8820/> and choose **Approval desk**. CI runs these exact commands
against the built wheels before every release. The quickstart does not install
Lintel, so this install has no GraphQL route. From a checkout,
`uv run python scripts/prepare_approval.py --lintel` installs the `lintel` extra
into `.cache/approval-runtime`. The script always builds `lintel-api` and
`umf-access-generated-executor` from the two commits CI pins and installs those
wheel files, so the package index cannot supply either one. That command
needs git and a network. The pinned projects build as Python wheels, so Rust
is not required. A fresh checkout needs `just approval-init`, then `just approval`.
Prerequisites are Python 3.13, uv, Bun, and Just, listed in
[the approval desk guide](examples/approval-desk/README.md). If `.cache/quality-lintel`
or `.cache/quality-umf` is left behind and is not a git checkout, delete that
directory and run the command again. A checkout that stopped during fetch
continues when you run it again. Running the script without `--lintel` leaves
Lintel in an existing `.cache/approval-runtime`. Delete that directory and run
the script again to install without it.

## Packages

All distributions share one version and one `v*` release tag. Each distribution
publishes from its own job under its own `pypi-<project name>` environment, so
failed publish jobs can be re-run after registering the next batch of PyPI
trusted publishers without duplicating files (`.github/workflows/release.yml`).

| PyPI name | Import | What it is |
|---|---|---|
| `novirhyza-batten` | `batten.contracts`, `batten.runtime`, `batten.tables`, `batten.asgi`, `batten.capabilities` and one module per capability (`batten.jobs`, `batten.notify`, `batten.messaging`, `batten.vector`, `batten.model`, `batten.permissions`, and the rest in [SERVICES.md](docs/SERVICES.md)) | Operation contracts, host runtime, table port, ASGI transport and app registry, and the declared-capability modules with their local providers |
| `novirhyza-batten-storage` | `batten.storage` | Portable object storage and a managed local filesystem store; no dependencies |
| `novirhyza-batten-local` | `batten.hosting.local`, `batten.hosting.databricks`, `batten.umf_postgres` | Local and Databricks hosts and the prepared PostgreSQL 18 provider (pgserver locally). Compiling needs the `authoring` extra; graph data on Truss needs the `truss` extra |
| `novirhyza-batten-d1` | `batten.d1` | Prepared UMF execution on Cloudflare D1 (tested against local sqlite3 only; see [SERVICES.md](docs/SERVICES.md)) |
| `novirhyza-batten-lintel` | `batten.lintel` | Optional Lintel GraphQL adapter (`[d1]` extra for D1); `novirhyza-batten-local[lintel]` selects it for PostgreSQL |
| `novirhiza-batten-testing` | `batten.testing` | Test support for applications on the Databricks host: batten's own preparation, provisioning and approval, host entries over prepared documents, and a fake workspace served over HTTPS. Built with every release and attached to the GitHub release; not on the package index yet. Not for an App or job install |
| `novirhyza-batten-approval-desk` | `approval_desk` | The example app (`batten-approval` command) |

## Development

```sh
uv sync --frozen --all-packages
bun install --frozen-lockfile
uv run python scripts/check.py        # boundaries, ruff, ty, oxlint, tsc, pytest
uv run python scripts/prepare_approval.py && uv run pytest -m integration && bun run test:native
```

The last line needs native PostgreSQL (pgserver) and a Playwright browser; it runs
in CI on every pull request that is ready for review. See [AGENTS.md](AGENTS.md) for the
layout and rules.

## More

[Microsite](https://documentdrivendx.github.io/batten/) ·
[Changelog](CHANGELOG.md) · [Roadmap](ROADMAP.md) ·
[Design records](docs/helix/README.md) · [Object storage](packages/batten-storage/README.md)

Dual licensed under [MIT](LICENSE-MIT) OR [Apache-2.0](LICENSE-APACHE).
Copyright Synaptiq.
