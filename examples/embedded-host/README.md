# Embed a Batten host in your own Databricks App

[app.py](app.py) is an application with its own page and its own route. It opens a Batten host in
its lifespan and mounts Batten's routes under `/api`. It shows the wiring and is not a finished
application. It is tested on local PostgreSQL with fabricated headers
(`tests/local/test_databricks_embedded.py`). It ran as an App on the
dev workspace on 2026-12-15 with a stand-in for its data, past one hour and through a restart.

Every route needs a person signed in through Databricks, `/` included. The host answers `/healthz`
without one, but the Databricks Apps proxy answers that path itself and never asks the host.

The host answers every `OPTIONS` request itself with an empty `204`, before the gate and before
this application's routes (`batten.serve` installs the layer).

`POST /submit` takes an optional `Idempotency-Key` header, a UUID. Send the same key when you repeat a
request whose answer you lost, and the action is not run twice.

## Prepare it

You need a release bundle `app.bab` of UMF tables with an operation named `submit` that some role may
call, and a Lakebase database. The
[time-tracker example](../time-tracker/databricks/README.md) shows how to build the
wheels, write `identities.json` and upload the source. An embedded deployment has no `app.js` or
`app.css`.

1. Write the deployment documents and review them. [stores.json](stores.json) asks for the durable
   audit record, which an embedded host must have.

   ```sh
   python scripts/prepare_databricks_app.py app.bab deployment identities.json \
     postgres:example/embedded-host --capabilities examples/embedded-host/stores.json --embedded \
     --authors user:author@example.com
   ```

2. Put the printed SHA-256, the App's exact HTTPS origin and the approved resource in
   [app.yaml](app.yaml). The secret `batten-host-material` is 64 random bytes, base64url.

3. Install the stores and the tables as the provisioning identity, before you deploy. The App never
   migrates.

   ```sh
   BATTEN_PROVISION_DATABASE_URL=... python -P -m batten.hosting.databricks stores-migrate app.bab \
     deployment --login RUNTIME_ROLE
   ```

   Then [install the tables](../../docs/helix/guide/developer/hosting-lakebase.md#install-umf-tables).

4. Deploy the App. `GET /api/readiness`, signed in, says whether the host can record a call and, with UMF tables, whether the installed tables are still the ones the host started with.
