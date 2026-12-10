# Batten D1 adapter

`novirhyza-batten-d1` executes digest-pinned `umf.d1-read/1` and
`umf.d1-write/1` artifacts. Use `GeneratedD1Execution` for selected reads
and fixed joins or `D1ReadWriteExecution` to add prepared commands.

```python
artifact = D1Artifact.load("umf-d1-read.json", expected_sha256="…")
adapter = D1BatchAdapter(primary_batch)
execution = GeneratedD1Execution(
    adapter,
    artifact,
    routes={"records.note": D1Route("Note", "primary")},
    cursor_secret=secret_bytes,
    capability_pins=selected_capabilities,
)
```

Supply that execution to `HostServices` with the host's identity and observation
providers. Set the application reference digest to `artifact.source_digest` and
use `execution.capabilities()` as the host's selected capability pins. Request
execution loads the admitted artifacts without a compiler.

Use `install_prepared_d1` and the write receipt installer through an
operator-owned atomic primary binding. For a forward migration,
`apply_prepared_d1_migration` checks the migration digest, both source digests,
and both schema heads against the admitted predecessor and successor read
artifacts. It submits one atomic batch. After a lost response, use
`inspect_prepared_d1` on a fresh primary binding to determine which expected
schema is installed before retrying.

`primary_batch` accepts a sequence of `(sql, parameters)` pairs and returns one
row list for each statement. Each permitted data read batches the artifact guard
with its selected SQL. The owner bind comes from the Host's verified person
actor. The adapter supports bounded string primary keys, string/Boolean/Decimal2
fields, owner-scoped lookup and page reads, and artifact-fixed inner joins with
qualified field projection. Decimal2 values leave as tagged decimal tokens.

The joined result uses `umf.d1-joined-read-result/1` inside the Host
`{schema, table}` result envelope. It carries D1 target pins and tagged scalar
values. Selected connections use the Host's prepared request protocol. The
Note/Task candidate replay exercises this path in CI through local SQLite only.
A run through Lintel Relay on managed Workers with D1 is manual and unqualified:
the `qualify` workflow has not run, so no Cloudflare result is recorded.
