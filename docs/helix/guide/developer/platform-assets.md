# Platform assets

Providers: [`batten.platform.local`](provider-platform-local.md), [`batten.postgres.platform`](provider-postgres-platform.md), [`batten.platform.databricks`](provider-platform-databricks.md). This page is the guide to using the capability; each provider page is the reference for its constructor, settings and limits.

`batten.platform` implements `batten.platform.assets/1`
([CONTRACT-010](../../02-design/contracts/CONTRACT-010-platform-assets.md)): an app carries
deployment packages and names resources owned elsewhere, and an operator deploys and verifies
them. The app never holds deployment authority.

## Declare

Put the manifest in `platform_assets`. A package lists its complete source closure, each file
with its SHA-256 and also present in the app's inventory. A requirement names an exact
interface and contract, the access it wants, a readiness predicate, and a source: a managed
package output or an external release output.

```python
settings = {"platform_assets": {
    "kind": "platform-assets", "requirement": "platform",
    "packages": [{"id": "prepare-reviews", "format": {"id": "batten.local.files", "version": "1"},
                  "entry": main, "sources": [main, seed],
                  "outputs": [{"id": "review-table", "interface": tables, "contract": contract}],
                  "depends_on": ["customer-table"]}],
    "requirements": [customer_table, review_table],
}}
```

Validation refuses duplicate IDs, dangling references, an output that does not match its
requirement's interface and contract, unlisted sources, two owners for one output, a
dependency on an optional requirement, and cycles, all before any effect.

## Deploy (operator)

```python
from batten.platform import Approval, Context, DeploymentService, parse_manifest
from batten.platform.local import LocalFilesProvider
from batten.platform.sqlite import SqliteLedger

service = DeploymentService(LocalFilesProvider(root), SqliteLedger(db), key, "staging",
                            externals={"customer-data-v3/customer-table": "shared/customers"})
manifest = parse_manifest(settings["platform_assets"])
plan = await service.plan(manifest, inventory, releases)       # read-only
receipt = await service.apply(manifest, inventory, files, Approval(plan.hash, "ops"),
                              "request-1", Context("ana", "ops", may_apply=True), releases)
```

A plan binds the manifest digest, provider, environment, external bindings, the provider's
observed revision and each package's change. Approval names the plan hash and the kinds of
change it permits. `apply` refuses a stale hash, records the request against its plan before
the first effect, and returns the original receipt when the same request is retried. Reusing a
request with another plan is `asset_invalid`. If a native call fails or its acknowledgement is
lost the receipt is `unsettled` and `deployment_unsettled` is raised; retrying the request (or
`recover`) observes what landed and records a new receipt that names the old one.

## Run (the app)

The host binds the service and receipt with `PlatformBindingConfig(service, receipt, inventory,
releases)`. Startup checks the receipt's signature and manifest digest and the provider's format
support; it never applies, migrates or grants access.

```python
from batten.platform import assets

client = assets(context)
review = await client.resolve("review-table")   # AssetRef(ref="prepare-reviews", access=...)
```

`resolve` inspects now: receipt, ownership, readiness and grants. A required requirement that
is not ready raises `asset_not_ready`; a refused grant `asset_denied`; an optional one that is
inactive returns `None`. The result is an opaque reference to use with the owning capability.
Audit records `platform:resolve:<id>` and its outcome.

## On Databricks

The bundle provider (`batten.platform.databricks`, format `batten.databricks.bundle/1`) deploys a
package as a Databricks asset bundle. The entry file is a JSON `databricks.yml` (JSON is valid
YAML) that may declare jobs, pipelines, schemas and volumes; anything else, including tables,
`artifacts`, `scripts` and variable lookups, is `asset_unsupported` before any effect. A package
may list `initialize` phases; each names a job in that bundle, runs once after a deploy and only
when the approval permits `initialize` (`Approval(plan, approver, {"create", "update",
"initialize"})`). A phase that fails leaves the receipt `unsettled` with the phase `pending`; the
next plan shows it and a new apply runs it.

The operator applies, from a workstation, under their own Databricks profile and a PostgreSQL
login of their own:

```
batten-databricks platform plan BUNDLE DEPLOYMENT --operator operator.json --sources DIR \
  --initiator ana --deployer ops
batten-databricks platform apply BUNDLE DEPLOYMENT --operator operator.json --sources DIR \
  --initiator ana --deployer ops --approve-plan HASH --approve create,update,initialize \
  --approver ops --request-id req-1
```

`operator.json` holds the binding (`root_path`, `target`, `environment`, a catalog allow list,
the securable each output maps to, the privilege each access maps to, and a typed readiness check
for each predicate) with no credentials. The environment supplies `BATTEN_PLATFORM_DATABASE_URL`,
`BATTEN_PLATFORM_KEY`, `DATABRICKS_HOST` and `DATABRICKS_CONFIG_PROFILE`. The profile is the only source of the CLI sign-in: the command runs `databricks auth token --profile P` with every `DATABRICKS_*` variable removed from that child's environment, so a profile that does not carry the workspace host fails even when the shell sets `DATABRICKS_HOST`. Audit frames print as JSON
lines. The deployed host lists `platform` in the stores binding, gives `DatabricksBindings.platform`
(a `PlatformOperator` with read access to the workspace), and reads the newest receipt from the
ledger; it cannot deploy, and refuses to start until an apply has run. The reference it gives an
application is an opaque handle, not a workspace name.

## Not built

Destroy (the Databricks provider has no delete path and a plan never emits one), ownership
transfer, migration phases, reading approvals from the permission ledger, and externally attested
receipts. Removing an app retains its assets. The Databricks bundle provider ran on the dev
workspace with a SQLite ledger; `batten-databricks platform` and the PostgreSQL ledger have not
run together there.
