<!-- provider: batten.platform.local -->
<!-- store: A local directory; the ledger is a SQLite file -->
<!-- evidence: Local tests -->
<!-- helix:publish audience=developer page=provider-platform-local kind=reference voice=onboarding budget=250 reviewed=2026-12-30/evaluator-providers-2/09e03b4ae2c6befa -->
<!-- helix:source packages/batten/src/batten/platform/local.py sha256:6a0235cff9e529f7 -->
<!-- helix:source docs/helix/guide/developer/platform-assets.md sha256:7e630819266b2d79 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-010-platform-assets.md sha256:b02cf079098d4ad1 -->

# batten.platform.local

`LocalFilesProvider` is the local provider of `batten.platform.assets/1`. An app carries deployment packages and names resources owned elsewhere. An operator deploys and verifies them, and the app never holds deployment authority. The package format is `batten.local.files/1`.

## Configuration

`LocalFilesProvider(root, grants=None)` takes the directory that receives deployed files and an optional map of grants. Build a `DeploymentService(provider, ledger, key, environment, externals=...)`. `externals` maps `<release>/<requirement>` to a resource that exists elsewhere. The ledger is `SqliteLedger(db)` from `batten.platform.sqlite`.

## Minimal example

```python
from batten.platform import Approval, Context, DeploymentService, parse_manifest
from batten.platform.local import LocalFilesProvider
from batten.platform.sqlite import SqliteLedger

service = DeploymentService(LocalFilesProvider(root), SqliteLedger(db), key, "staging",
                            externals={"customer-data-v3/customer-table": "shared/customers"})
manifest = parse_manifest(settings["platform_assets"])
plan = await service.plan(manifest, inventory, releases)
receipt = await service.apply(manifest, inventory, files, Approval(plan.hash, "ops"),
                              "request-1", Context("ana", "ops", may_apply=True), releases)
```

## Local testing

This provider and the SQLite ledger are the stand-ins for [batten.platform.databricks](provider-platform-databricks.md) and [batten.postgres.platform](provider-postgres-platform.md). Tests are in `tests/platform_assets`.

## Known limits

- A plan is read-only. Approval names the plan hash and the kinds of change it permits, and `apply` refuses a stale hash.
- Reusing a request with another plan is `asset_invalid`. If a native call fails or its acknowledgement is lost, the receipt is `unsettled` and `deployment_unsettled` is raised.
- There is no destroy, ownership transfer or schema migration. Removing an app retains its assets.
- Receipts are signed with an operator key shared by the deployer and the application, not by an external attestation service.
- Approval is the plan hash and kinds the operator passes in. It is not read from the permission ledger.
