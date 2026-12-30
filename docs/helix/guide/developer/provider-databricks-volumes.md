<!-- provider: batten.databricks.volumes -->
<!-- store: A Unity Catalog volume, through the Files API -->
<!-- evidence: Files API 2.0 ran on the dev workspace; 3.0 features unproven there and refused; fake Files API in CI -->
<!-- helix:publish audience=developer page=provider-databricks-volumes kind=reference voice=onboarding budget=500 reviewed=2026-12-30/evaluator-providers-1/3f83057689d2c031 -->
<!-- helix:source packages/batten-storage/src/batten/databricks/volumes/__init__.py sha256:e3cb7f15c4cb5b9c -->
<!-- helix:source packages/batten-storage/README.md sha256:cfbf3a254e448480 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-006-object-storage.md sha256:3cbba7b1dda2b976 -->

# batten.databricks.volumes

An adapter over the Files API for a Unity Catalog volume. It implements `batten.storage.objects/1` on Databricks. The adapter is standard library only: the host supplies a `FilesApi` (one blocking request method), and
`batten.hosting.databricks` supplies the `http.client` transport.

## Configuration

The operator writes a `volumesBinding`. Required keys are `provider` (`batten.databricks.volumes`), `resource`,
`workspace_ref` (`default`), `volume_root` and `limits`. Optional keys are `authority_ref` and `files_api`.

| Key | Values | Meaning |
|---|---|---|
| `authority_ref` | `person` (default) or `app` | `person` sends the signed-in person's own token. `app` uses the app's service principal and is an explicit choice |
| `files_api` | `2.0` or `3.0` | Must equal the host's `FilesHost.bounds.api` |
| `limits` | A full `Limits` mapping of integers | Chunk, part and transfer bounds |

The release declares the storage resource. For uploads, set the store's `max_chunk_bytes` to at least 64 KiB.

## Minimal example

This follows the binding in `tests/local/test_databricks_files.py`, which uses these resource and path names. `limits` is a mapping, described below the example.

```json
{
  "provider": "batten.databricks.volumes",
  "resource": "attachments",
  "workspace_ref": "default",
  "volume_root": "/Volumes/fabricated/lab/objects/app-a",
  "authority_ref": "person",
  "limits": "<a mapping of every Limits field>"
}
```

`limits` must hold exactly the fields of `batten.storage.Limits`. Each is a positive integer: `max_object_bytes`,
`max_chunk_bytes`, `max_page_items`, `max_scan_entries`, `max_key_bytes`, `max_depth`, `max_cursor_bytes`,
`cursor_ttl_seconds`, `operation_timeout_ms`, `max_transfer_buffer_bytes`, `max_active_transfers`, `max_parts`,
`max_part_bytes`, `max_active_uploads`, `max_retained_uploads`, `upload_ttl_seconds`, `max_parallel_parts`,
`max_backend_requests_per_page`, `max_page_buffer_bytes` and `max_retry_attempts`. A missing or extra field refuses the binding. The storage schema
(`docs/helix/02-design/schemas/storage.schema.json`) lists `authority_ref` as required and has no `files_api` key; the code defaults `authority_ref` to `person` and accepts `files_api`.

## Local testing

Tests run against `batten.databricks.volumes.fake.FakeFilesApi`, which models only documented behavior; each
assumption about the service is a named switch there. The probes P1 to P14 in
`batten.hosting.databricks._probes` (`--api 2.0|3.0`) ask a real workspace what the service does.

## Known limits

- Files API 2.0 works on a real workspace (dev workspace, 2026-12-09) and offers `read_range` only: no ETag, no
  conditional writes, no multipart and no atomic publication. A read during an overwrite can break off
  (`io_failure`; retry it).
- Files API 3.0 is a Beta that an administrator must turn on. On the dev workspace every 3.0 call answered
  `PERMISSION_DENIED`, so its conditional writes and multipart upload are unproven and refused.
- Person mode gives native attribution, not isolation inside the volume: every person needs WRITE VOLUME, and a person
  can write around the app from a notebook.
- Background jobs, batches and service callers have no person and are refused in person mode.
- Upload sessions and cursors are process-local. After a restart an upload is `upload_invalid`.
- Orphaned uploads are journaled under `<root>/.batten-uploads/`. An operator aborts expired ones with
  `python -m batten.hosting.databricks._sweep` (report only unless `--apply`).
- Keys containing a tab, or ending in a dot, are refused by the service.

See [Move files](hosting-local.md#move-files) for uploads and downloads through the host.
