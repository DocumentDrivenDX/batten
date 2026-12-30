<!-- provider: batten.permissions.sqlite -->
<!-- store: A SQLite event log with a hash chain -->
<!-- evidence: Local tests -->
<!-- helix:publish audience=developer page=provider-permissions-sqlite kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-2/64917bf92280a082 -->
<!-- helix:source packages/batten/src/batten/permissions/sqlite.py sha256:50df1f638a7d997c -->
<!-- helix:source docs/helix/guide/developer/permission-requests.md sha256:48bbe5ed82a45078 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-027-permission-requests.md sha256:fcf3fc30698c31eb -->

# batten.permissions.sqlite

`SqliteEventStore` is the local store behind the permission ledger of `batten.permissions/1`. An application's manifest only asks. The ledger records the ask, who agreed and when it stopped being true, and the host checks each call against it.

## Configuration

`SqliteEventStore(path)` takes the database file, and `Ledger(store, policy=...)` wraps it. A local profile can switch on default allow with a `permissions` section that names an absolute ledger path.

```json
{"permissions": {"mode": "default-allow", "ledger": "/home/me/.batten/ledger.sqlite3"}}
```

`default-allow` is the only mode a profile accepts. A reviewed ledger is bound in code. The Databricks host does not read profiles and refuses default allow.

## Minimal example

```python
from batten.capabilities import PermissionBindingConfig, permission_drafts
from batten.permissions import Approver, Ledger
from batten.permissions.sqlite import SqliteEventStore

ledger = Ledger(SqliteEventStore(path))
requests = await ledger.submit("review-queue", "r2", artifact_sha256, permission_drafts(settings),
                    requested_by="author", authors=["author"])
await ledger.decide(requests[0].id, "approve", Approver("ops", frozenset({"operator"})),
                    decision_id="d-1", expected_version=1)
grants = await ledger.grants("review-queue", "r2")
binding = PermissionBindingConfig(ledger, "review-queue", "r2", grants)
```

## Local testing

`default_allow(ledger, ...)` with `LOCAL_POLICY` submits what the manifest asks for and approves it all as `local-default`. Every such decision is logged with the note "default allow: not reviewed". Use-time checks and revocation work as usual.

Do not use default allow on a shared or deployed host. Tests are in `tests/permissions`.

## Known limits

- `ledger.verify()` recomputes the hash chain, and a ledger whose events do not match is refused on load as `ledger_unavailable`. The chain alone does not stop someone who can write rows from extending it.
- `SqliteEventStore` writes with `BEGIN IMMEDIATE` and a last-sequence check, so concurrent writers on one machine cannot fork history. Nothing is deleted.
- A ledger built with the normal policy refuses `default_allow`.
- The command line has no flag for default allow.
- Approver notifications, workspace-group roles, a history view and the grant ID in audit frames are not built.
