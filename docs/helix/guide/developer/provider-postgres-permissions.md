<!-- provider: batten.postgres.permissions -->
<!-- store: PostgreSQL event tables with an HMAC under a key held outside the database -->
<!-- evidence: Ledger store tests ran on Lakebase (2026-12-09); the approval app and CLI approved and revoked requests there -->
<!-- helix:publish audience=developer page=provider-postgres-permissions kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-2/7073d2aa0e2f9d7a -->
<!-- helix:source packages/batten-local/src/batten/postgres/permissions.py sha256:dd81f7783b3faf4d -->
<!-- helix:source docs/helix/guide/developer/permission-requests.md sha256:48bbe5ed82a45078 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-027-permission-requests.md sha256:fcf3fc30698c31eb -->

# batten.postgres.permissions

`PostgresEventStore` is the Databricks provider of the permission ledger. Every event and the head row carry an HMAC-SHA256, so a person who can insert rows cannot extend the chain without the key.

## Configuration

`PostgresEventStore(source, ledger='default', *, keys)` takes a `LedgerKeys(current, retired=())`. Set `BATTEN_LEDGER_KEY` as a base64url key of at least 32 bytes. The host requires it when `permissions` is in the stores binding's `components`. Retired keys only verify.

Approvers decide through the operator command `batten-databricks permissions` or through the approval app. Their roles are a static table pinned by SHA-256.

## Minimal example

```python
from batten.permissions import Ledger
from batten.postgres.permissions import COMPONENT, LedgerKeys, PostgresEventStore

await source.prepare([COMPONENT])
store = PostgresEventStore(source, "default", keys=LedgerKeys(current=key))
ledger = Ledger(store)
```

`source` is a `ConnectionSource`. See [Permission requests](permission-requests.md) for the flow.

## Local testing

Run against native PostgreSQL 18 (`tests/permissions`, `tests/stores`). A test can submit 25 concurrent requests from each of four instances and verify the chain and MAC. The ledger integrity, provisioning and privilege tests need a separate provisioner login or a superuser, so they did not run on Lakebase.

## Known limits

- A MAC, chain, gap or head check that fails is `ledger_unavailable` with detail `integrity`.
- A Databricks job run reads the ledger when it starts. A revoked required grant stops the next run, and a run that has already started is not stopped.
- Workspace groups do not confer approver roles, and there is no approver notification.
- Approval uses the default policy, so a host with a custom policy needs an app configured alike.
- A Lakebase credential lasts one hour. The approval app can renew it when the approvers file names the endpoint. That was tested against an imitation of Lakebase, not a workspace. Its `permissions` command still takes a DSN.
- There is no federated approver for resource owners outside the operator.
