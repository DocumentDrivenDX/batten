# Batten object storage

`novirhyza-batten-storage` supplies portable async storage protocols and the first
local filesystem provider. It has no third-party runtime dependencies. Importing
`batten.storage` does not import `batten.storage.local` or any cloud adapter.

The provider needs a dedicated owner-only managed directory on a qualified POSIX
filesystem, advisory locks, no-follow directory descriptors and atomic rename.
Logical key segments are limited to 120 UTF-8 bytes by this encoded local layout.
Other writers must use this provider. It does not adopt arbitrary existing files.
Atomic visibility does not promise power-loss durability or network-filesystem
qualification. The complete Batten application runtime is separate work.

A trusted host supplies a complete `Limits` value through its typed configuration,
a stable opaque identity bound to actor/application/resource/profile revision, and
an `Authority` implementation. `check(operation, key, features)` enforces current
permissions, including requested optional features; `observe(...)` records safe
outcomes and metrics through the host's attribution and telemetry services.
Never accept an application-provided identity as authorization.

```python
from batten.storage.local import create_store, initialize

# Explicit maintenance, once, against an approved empty absolute root.
await initialize(approved_root)
provider = create_store(approved_root, resolved_limits)  # pure; no I/O
await provider.prepare()
objects = provider.bind(host_authority)
try:
    receipt = await objects.write("reviews/demo.txt", b"Fabricated review")
    async with objects.open_read(receipt.info.key) as content:
        async for chunk in content:
            await consume(chunk)
finally:
    await objects.aclose()  # shared provider and published bytes remain
    await provider.aclose()
```

Writes default to create-only. Explicit `Any()` permits replacement; `Matches`
requires an opaque current revision. Read ranges, SHA-256 verification, bounded
listing and multipart sessions use the same scoped handle. Listing is shallow by
default; `recursive=True` is explicit. `detail="basic"` leaves unavailable summary
fields null and never performs per-object metadata enrichment. Cursors are opaque,
request-bound, expiring and invalid after restart. Listing is live, not a snapshot.

Resuming uploads across handles/restart requires the original identity, unchanged
limits/profile and `resumable_upload` permission. Sessions without that permission
request abort when their originating handle closes. Upload expiry is enforced on
access; private expired staging is reclaimed on later upload admission. An uncertain
completion remains uncertain; matching bytes never synthesize a receipt. Abort
cannot undo a published object. No random range mutation or append API is exposed.

Build and prove the installed artifact from the repository root using the common
quality command in the root README. `tests/storage/test_distribution.py` builds a
wheel, installs without dependencies into a clean environment, and checks imports.
This source wheel has not been uploaded to a package registry.

## Unity Catalog Volumes (Databricks)

`batten.databricks.volumes` is an adapter over the Files API 3.0 (Beta) for a Unity Catalog
volume. It is stdlib only: the host supplies a `FilesApi` (one blocking request method) and
`batten.hosting.databricks` supplies the `http.client` transport and the operator's
`volumesBinding`. Tests run it against `batten.databricks.volumes.fake.FakeFilesApi`, which models
only documented behaviour; every assumption about what the service does is a named switch there.
**It has not worked against a workspace.** On the dev workspace (2026-12-08) every Files API 3.0 call was refused or answered 404: the service says the 3.0 API is not enabled, and an administrator must switch that preview on. Probes P1 to P14 (`batten.hosting.databricks._probes`)
ask what the service really does; until a run changes `PROVEN_ON_WORKSPACE`, the adapter claims
only reads, ranges, digest-verified transfers and multipart upload. A requirement for
`create_only`, `conditional_replace` or `conditional_delete` is refused at admission, and
atomic publication and `resumable_upload` are not offered.

- **Credential.** The default is the signed-in person's own forwarded token (`authority_ref`
  absent or `person`). Background jobs, batches and service callers have no person and are
  refused (`denied`, nothing sent). A token is valid for the request that carried it; an upload
  that spans requests gets a fresh token each call and fails `denied` once the person is gone.
  Unity Catalog grants are per volume, so every person needs WRITE VOLUME on it: per-person mode
  gives native attribution, not isolation inside the volume, and a person can write around the
  app from a notebook. `prepare()` sends nothing; a directory one person's token made is not
  assumed for another. `authority_ref: app` uses the app's service principal and is an explicit choice.
- **Sessions and cursors** are process-local: after a restart an upload is `upload_invalid` and a
  cursor `cursor_invalid`.
- **Orphaned uploads.** Each open native upload is journaled under `<root>/.batten-uploads/`.
  An operator aborts expired ones with
  `uv run python -m batten.hosting.databricks._sweep --host https://<workspace> --token-file <file> --root <volume root>`
  (report only; add `--apply`). A session the operator's credential may not abort is kept and
  listed by journal name.
