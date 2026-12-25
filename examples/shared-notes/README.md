# Notes with one owner each, on the shared person role

A small release for trying a shared table installation (SD-035) on Lakebase. Its model has one table and
`owner` rules only, because the first shared release of UMF refuses group rules and `currentPrincipal`. It needs
no application code: the standalone host serves its two operations, `list_notes` and `add_note`.

- `notes.umf.json`: the model. Wrap it as `notes.bab` as the [time tracker](../time-tracker/README.md) does, adding `"authorization": {"list_notes": {"kind": "roles", "roles": ["member"]}, "add_note": {"kind": "roles", "roles": ["member"]}}` to the manifest.
- `capabilities.json`: the stores binding the shared profile needs, `audit` and `identity`.
- `table-configuration.json`: the configuration for `tables-prepare` and `tables-migrate --install`. Put the
  database's reader role in place of `databricks_reader_fill_in`.
- `identities.example.json`, `app.yaml`: the roster and the App's start file, with values to fill in.
- `page/`: two placeholder files the standalone host pins; the example is used through its API.

Pass `--data-binding` a file with `{"provider": "batten.umf_postgres.hosted", "settings": {"connection": "dsn", "identity": "shared"}}`
and no `--embedded`. A call is `POST /api/operations/add_note` with `{"inputs": {"note_id": {"string": "n1"},
"note_owner": {"string": "workspace-user:<your workspace user id>"}, "note_body": {"string": "..."}}, "phase": "invoke",
"key": "<a lowercase UUID>"}`; a note owned by anybody else is refused. The steps are in the
[hosting guide](../../docs/helix/guide/developer/hosting.md#install-on-the-shared-person-role).
