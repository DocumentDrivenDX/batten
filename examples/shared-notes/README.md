# Notes with one owner each, on the shared person role

A small release for trying a shared table installation (SD-035) on Lakebase. Its model has one table and
`owner` rules only, because the first shared release of UMF refuses group rules and `currentPrincipal`. It needs
no application code: the standalone host serves its two operations, `list_notes` and `add_note`. The native
shared tests load this model and configuration, so CI keeps them true. The workspace run used this model under the
module name `notes` (schema `notes_app`, roles `notes_*`); the names were aligned with the tests afterwards, so the
example is not byte-identical to what ran.

- `notes.umf.json`: the model. Wrap it as `notes.bab` as the [time tracker](../time-tracker/README.md) does, adding
  `"authorization": {"list_notes": {"kind": "roles", "roles": ["member"]}, "add_note": {"kind": "roles", "roles": ["member"]}}`
  to the manifest.
- `capabilities.json`: the stores binding the shared profile needs, `audit` and `identity`. Pass it as `--capabilities`.
- `table-configuration.json`: the configuration for `tables-prepare` and `tables-migrate --install`. The tests
  use the part before `identityKeyReaders`; the rest names what Lakebase owns. Put the database's reader role in
  place of `databricks_reader_fill_in`, and keep no `toleratedExtensions`: there is no document search.
- `identities.example.json`, `app.yaml`: the roster, with one `member`, and the App's start file, with values to fill in.
- `page/`: two empty files the standalone host pins as its page; the example is used through its API.

Prepare it as a standalone host, with no `--embedded` and no application wheel: `--wheels` holds Batten's four
wheels and nothing else, and `--data-binding` takes `{"provider": "batten.umf_postgres.hosted", "settings":
{"connection": "dsn", "identity": "shared"}}`. Copy `page/` into the deployment folder first, or the preparation
stops with `No such file ... app.js`. The App runs `python -P -m batten.hosting.databricks notes.bab deployment`.
`stores-migrate` takes `--login` of the host login and no `--platform-extension`. The release asks for no
permissions, so nothing is approved and the App needs no `ledger-key`.

`BATTEN_POSTGRES_RESOURCE` in `app.yaml` is a name the host compares with the deployment's. It is not a resource to
attach: the App has no database resource, only secret resources (see the
[hosting guide](../../docs/helix/guide/developer/hosting.md#install-on-the-shared-person-role)).

A call is `POST /api/operations/add_note` with `{"inputs": {"note_id": {"string": "n1"}, "note_owner": {"string":
"workspace-user:<your workspace user id>"}, "note_body": {"string": "..."}}, "phase": "invoke", "key": "<a lowercase UUID>"}`.
Values are typed: plain strings answer `invalid`. An upper-case key answers `invalid_key`. A note owned by anybody
else answers `denied`.
