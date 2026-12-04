# Capability lab

[capability-lab.settings.json](capability-lab.settings.json) declares one of everything an
application can ask a Batten host for: secrets and egress, scheduled jobs (cron and interval),
notifications, graph data, realtime channels, governed data, model aliases, vector search,
messaging (queue and topic), platform assets, a headless browser source, an ontology and a
service consumer. It is pure declaration: no application code, no hooks, no credentials, all
names fabricated.

`tests/lab` checks that it declares every capability setting the host knows, that every
declaration parses, that it asks for every kind of permission and every risk class, that each
capability refuses to start until the operator binds it, and that local default-allow approves
all of it.

## Next

These layers are not built yet, in order:

1. Bind the local providers (SQLite stores, an in-memory broker, fakes of the outside world) and
   admit the whole lab.
2. Add hooks, one operation per provider feature, and run them through the local host.
3. Run the same operations against the Databricks host once it admits hooks and capabilities.
4. List each provider feature in `docs/services.json` and fail the checks when one has no lab
   operation.
