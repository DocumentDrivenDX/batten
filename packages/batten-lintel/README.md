# Batten Lintel adapter

`batten.lintel` exposes prepared GraphQL APIs through Batten's Host. The
application configures its actor resolver and mounts the Lintel router with
`batten.lintel.asgi.HostScopeIngress`.

Install `novirhyza-batten-local[lintel]` for the PostgreSQL host. For D1,
install `novirhyza-batten-lintel[d1]` and compose a D1 execution provider.
The D1 extra selects the Lintel 0.1.0a8 candidate, which admits the D1 read
profile in prepared API 3. D1 deployment consumes the prepared API and read
artifact, each independently pinned at build time.

For D1, define `D1ExposureRecordRoot` entries for the prepared Record
lookups. Derive the Host's selected capability pins with
`d1_selected_capabilities`. Supply the admitted D1 artifact and API to
`LintelExecution`. The Host continues to authorize and audit every dispatched
Record operation.
