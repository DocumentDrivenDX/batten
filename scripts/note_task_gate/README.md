# Note/Task qualification

`pins-20261209-postgres.json` is the list of SHA-256 pins the gate reads for the revised PostgreSQL packet members; it is an input to `gate.py`, not a receipt or evidence.

The gate verifies every file in the durable Note/Task packet before it uses
the prepared artifacts. The PostgreSQL hosts use the packet's macOS, Linux,
and Databricks Apps runtime closures. The catalog Workers target uses the
same UMF source and D1 artifacts with newer Batten and Lintel wheels.

## Catalog Workers

Use the extracted packet directory from `prepare_ci.py`. Supply the six
wheels listed in `catalog.py` and a `SHA256SUMS.json` object that maps each
wheel filename to its SHA-256 digest. Keep the manifest digest with the
release record.

```sh
python scripts/note_task_gate/gate.py verify-catalog \
  --packet "$release_packet" --receipt "$preflight_receipt" \
  --catalog-wheelhouse "$wheelhouse" --catalog-lock-sha256 "$lock_sha256"

python scripts/note_task_gate/gate.py workers-catalog \
  --packet "$release_packet" --receipt "$workers_receipt" \
  --catalog-wheelhouse "$wheelhouse" --catalog-lock-sha256 "$lock_sha256" \
  --cloudflare-account "$qualification_account"
```

Preflight verifies the input packet and installs the six wheels offline
into a temporary staging directory. The managed run deploys a private Worker
and Workflow with a fresh D1 database. It checks writes, receipt recovery,
owner-scoped joins, Relay pages, mutation audit, and the prepared migration.
The migration replay forces a rollback and then verifies the successor after
a lost response. The run deletes the Worker, Workflow, and database.

## GitHub Actions

Package the six wheels and `SHA256SUMS.json` at the root of
`note-task-catalog-wheels.zip`. Attach it to a Batten release with a
`note-task-catalog-` tag. Set these repository variables for the Note/Task
workflow.

- `BATTEN_CATALOG_RELEASE` holds the release tag.
- `BATTEN_CATALOG_ASSET_SHA256` holds the ZIP digest.
- `BATTEN_CATALOG_LOCK_SHA256` holds the manifest digest.

When configured, the preflight receipt records the catalog wheel pins. The
Workers runner requires all three pins and independently verifies the asset
before deploying.
The Databricks Apps job uses its own x86-64 PostgreSQL reader wheelhouse.

## Catalog PostgreSQL readers

The macOS and Linux jobs use platform-specific reader wheelhouses with the
same generated Note/Task artifacts. Each wheelhouse contains only wheels,
`reader.lock`, and `SHA256SUMS.json`. The manifest pins the lock and every
wheel. The gate installs the reader offline and checks its installed files
and compiler-free imports. A catalog wheelhouse may also pin `admin.lock` and the
`umf-migration-runtime` wheel. The gate installs the standalone administrator
in its own environment. The December packet contains the regenerated PostgreSQL
read, write, Lintel, and migration artifacts for the same Note/Task source.
The initial and forward plans use `umf.prepared-table-migrations/2`. The runtime
checks approved artifact and plan digests, and the gate checks which artifacts
ran. Receipts record compiler absence, data preservation, rollback, and
committed-head recovery.

The CI workflow reads `BATTEN_POSTGRES_RELEASE` for the release tag. Set
`BATTEN_POSTGRES_MACOS_ASSET_SHA256` and
`BATTEN_POSTGRES_LINUX_ASSET_SHA256` for the corresponding
`note-task-postgres-macos.zip` and `note-task-postgres-linux.zip` assets.
Use `BATTEN_POSTGRES_MACOS_MANIFEST_SHA256` and
`BATTEN_POSTGRES_LINUX_MANIFEST_SHA256` for the manifest digests.

On macOS, set `BATTEN_GATE_PYTHON` and `BATTEN_GATE_PG_BIN` to the executables
pinned in `toolchain-20261111.json`. The gate downloads the pinned uv executable
from its release wheel and removes it after the run. Set `BATTEN_GATE_UV` to use a
preinstalled copy with the same digest.

For Databricks Apps, set `BATTEN_POSTGRES_APPS_RELEASE`,
`BATTEN_POSTGRES_APPS_ASSET_SHA256`, and `BATTEN_POSTGRES_APPS_MANIFEST_SHA256`
for the `note-task-postgres-apps.zip` archive. The Apps gate stages the prepared
application and verifies the reader wheel installation and compiler absence
before it exercises the deployed routes. It installs the administrator from
its own lock and uses the prepared migrations from the shared durable packet.

When all readers and the Workers wheelhouse come from the same Batten commit,
the archive assets can share one `note-task-catalog-` release tag. Keep a separate
archive and manifest digest for each host so a runner can verify just its inputs.
