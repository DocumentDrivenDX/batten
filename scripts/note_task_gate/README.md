# Note/Task qualification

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
The other three matrix entries continue to report against their pinned
PostgreSQL runtimes.

On macOS, set `BATTEN_GATE_PYTHON` and `BATTEN_GATE_PG_BIN` to the executables
pinned in `toolchain-20261111.json`. The gate downloads the pinned uv executable
from its release wheel and removes it after the run. Set `BATTEN_GATE_UV` to use a
preinstalled copy with the same digest.
