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

## On Lakebase

Name the endpoint in `approvers.json`, so the digest covers it too:

```json
{
  "approvers": {"user:ana@example.com": {"id": "<forwarded user id>", "roles": ["operator"]}},
  "lakebase": {
    "endpoint": "projects/<p>/branches/<b>/endpoints/<e>",
    "host": "<endpoint host>",
    "database": "<database>"
  }
}
```

Remove `BATTEN_DATABASE_URL` from `app.yaml` and set `ENDPOINT_NAME` there. The Apps runtime sets
`PGHOST`, `PGDATABASE` and `PGUSER` for a database resource; they must match the file. The app
then mints a password for each new connection, so it keeps working after a token expires.
Install `novirhyza-batten-local[lakebase]`.

## What has run

The app and the CLI ran on the dev workspace against Lakebase on 2026-12-09 (`scripts/workspace_host.py`). The probe wrapper (`scripts/probes/host_app/approval.py.template`) passed a DSN built from one Lakebase credential minted at start, not `BATTEN_DATABASE_URL`. The Lakebase setting above is newer than that run: it was tested against an imitation of Lakebase, not on a workspace.
