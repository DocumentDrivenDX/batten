<!-- provider: batten.storage.local -->
<!-- store: A dedicated managed directory on a POSIX filesystem -->
<!-- evidence: Tested locally on a managed POSIX namespace; no Databricks behavior implied -->
<!-- helix:publish audience=developer page=provider-storage-local kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-3/d64d284b85b6e49a -->
<!-- helix:source packages/batten-storage/src/batten/storage/local/__init__.py sha256:199bbd9f724cc16d -->
<!-- helix:source packages/batten-storage/README.md sha256:cfbf3a254e448480 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-006-object-storage.md sha256:3cbba7b1dda2b976 -->

# batten.storage.local

A managed local directory that implements `batten.storage.objects/1`: scoped byte objects with conditional writes,
pinned range reads, SHA-256 verification, bounded listing and multipart uploads. It ships in
`novirhyza-batten-storage`, which has no third-party runtime dependencies.

## Configuration

The root must be a dedicated, owner-only directory on a qualified POSIX filesystem with advisory locks, no-follow
directory descriptors and atomic rename. Other writers must not use it; the provider does not adopt existing files.
A trusted host supplies:

- a complete `Limits` value from its typed configuration;
- an identity bound to actor, application, resource and profile revision;
- an `Authority` whose `check(operation, key, features)` enforces current permissions and whose `observe(...)`
  records outcomes.

Key segments are limited to 120 UTF-8 bytes by the on-disk layout.

## Minimal example

```python
from batten.storage.local import create_store, initialize

await initialize(approved_root)                      # once, against an empty absolute root
provider = create_store(approved_root, resolved_limits)   # pure; no I/O
await provider.prepare()
objects = provider.bind(host_authority)
try:
    receipt = await objects.write("reviews/demo.txt", b"Fabricated review")
    async with objects.open_read(receipt.info.key) as content:
        async for chunk in content:
            await consume(chunk)
finally:
    await objects.aclose()
    await provider.aclose()
```

Writes are create-only by default. `Any()` permits replacement and `Matches` requires an opaque current revision.

## Local testing

This provider is the stand-in for the Volumes provider. `tests/storage` covers conditional publication, pinned
range reads, bounded listing, integrity and upload recovery, and `tests/storage/test_distribution.py` builds the
wheel and imports it in a clean environment.

## Known limits

- Atomic visibility does not promise power-loss durability, and no network filesystem is qualified.
- Cursors and upload sessions do not survive a restart. Resuming an upload needs the original identity, unchanged
  limits and the `resumable_upload` permission.
- An uncertain completion stays uncertain; matching bytes never produce a receipt. Abort cannot undo a published
  object.
- No random range mutation or append API.
- The package has not been uploaded to a package registry as a source wheel.

See [batten.databricks.volumes](provider-databricks-volumes.md) for the Databricks provider.
