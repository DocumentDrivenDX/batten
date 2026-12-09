# The permission approval app on Databricks Apps

A release whose required permissions are pending cannot start, so approving them cannot be a
feature of that release. This is a second Databricks app that opens the same PostgreSQL ledger
(`batten.postgres.permissions`, in the `batten.postgres.stores` schema) and lets the people the
operator names decide requests and revoke grants. See the
[guide](../../../docs/helix/guide/developer/permission-requests.md).

1. Copy [approvers.example.json](approvers.example.json) to `approvers.json` in the app source
   directory and replace each person, with the exact email and user ID the Apps proxy forwards.
   Roles are `operator`, `secret-owner` and `owner:<key prefix>`; groups confer nothing.
2. Put its SHA-256 in `BATTEN_APPROVERS_SHA256` in [app.yaml](app.yaml). The app refuses to
   start if the file differs.
3. Give the app the same database resource, `BATTEN_LEDGER_KEY` secret and schema as the hosts
   it serves. Its database login needs only the stores runtime role; it never migrates.
4. Set `BATTEN_APP_ORIGIN` to the app's own `https://` origin, and `BATTEN_IDENTITY_VERIFICATION`
   to `headers` or `token` as for the release.

The app and the CLI ran on the dev workspace against Lakebase on 2026-12-09 (`scripts/workspace_host.py`). The Apps runtime sets `PGHOST`, `PGDATABASE` and `PGUSER` for a database resource but not `ENDPOINT_NAME`; this app takes a DSN, so its `BATTEN_DATABASE_URL` is built from a credential minted for the app's service principal (that script's `probes/host_app/approval.py.template`).
