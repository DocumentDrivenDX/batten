<!-- provider: batten.platform.databricks -->
<!-- store: A Databricks asset bundle, deployed through the Databricks CLI -->
<!-- evidence: Ran on the dev workspace with a SQLite ledger -->
<!-- helix:publish audience=developer page=provider-platform-databricks kind=reference voice=onboarding budget=350 reviewed=2026-12-30/evaluator-providers-2/0d8354666a7b13d7 -->
<!-- helix:source packages/batten/src/batten/platform/databricks.py sha256:1b953a3ef4af0219 -->
<!-- helix:source docs/helix/guide/developer/platform-assets.md sha256:7e630819266b2d79 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-010-platform-assets.md sha256:b02cf079098d4ad1 -->

# batten.platform.databricks

`BundleProvider` deploys a package as a Databricks asset bundle for `batten.platform.assets/1`. The package format is `batten.databricks.bundle/1`, and the entry file is a JSON `databricks.yml` (JSON is valid YAML) that may declare jobs, pipelines, schemas and volumes.

## Configuration

`BundleProvider(api, binding, clock=time.time)` takes a `Binding` with these fields:

| Field | Meaning |
|---|---|
| `root_path`, `target`, `environment` | Where the bundle deploys |
| `catalogs` | The catalog allow list |
| `outputs` | The securable each output maps to |
| `access_map` | The privilege each access maps to |
| `readiness` | A typed `Check` for each predicate |
| `limits` | `Limits(files=200, file_bytes=1048576, total_bytes=8388608, resources=100)`; settable in code only |

Put the binding under `binding` in `operator.json`, with no credentials. The command reads `root_path`, `target`, `environment`, `catalogs`, `outputs`, `access_map` and `readiness` from it, so it always uses the default `limits`.

The command writes to the deployment's PostgreSQL ledger ([batten.postgres.platform](provider-postgres-platform.md)). Set `BATTEN_PLATFORM_DATABASE_URL`, `BATTEN_PLATFORM_KEY`, `DATABRICKS_HOST` and `DATABRICKS_CONFIG_PROFILE` in the environment. The profile is the only source of the sign-in.

## Minimal example

```sh
batten-databricks platform plan BUNDLE DEPLOYMENT --operator operator.json --sources DIR \
  --initiator ana --deployer ops
batten-databricks platform apply BUNDLE DEPLOYMENT --operator operator.json --sources DIR \
  --initiator ana --deployer ops --approve-plan HASH --approve create,update,initialize \
  --approver ops --request-id req-1
```

## Local testing

Pass a fake `BundleApi`, or wrap a real one in `ReadOnly` so plans cannot write. [batten.platform.local](provider-platform-local.md) is the stand-in for application tests. Tests are in `tests/platform_assets`.

## Known limits

- Tables, `artifacts`, `scripts` and variable lookups are `asset_unsupported` before any effect.
- A package may list `initialize` phases. Each names a job in the bundle, runs once after a deploy, and runs only when the approval permits `initialize`. A phase that fails leaves the receipt `unsettled`.
- There is no delete path, so a plan never emits a delete.
- A plan is checked for staleness by a hash of markers, live job and pipeline settings, and schema and volume definitions. It is not checked by native object versions.
- There is no separate audit stream for a deployment. The receipt and the plan, apply, recover and phase frames go to the service's audit callback.
- The command runs `databricks auth token --profile P` with every `DATABRICKS_*` variable removed, so a profile without the workspace host fails.
