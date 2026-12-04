# Capability lab

[capability-lab.settings.json](capability-lab.settings.json) declares one of everything an
application can ask a Batten host for: secrets and egress, scheduled jobs (cron and interval),
notifications, graph data, realtime channels, governed data, model aliases, vector search,
messaging (queue and topic), platform assets, a headless browser source, an ontology and a
service consumer. It is pure declaration: no application code, no hooks, no credentials, all
names fabricated.

[capability-lab.operator.json](capability-lab.operator.json) is the operator's side, also data: the
fabricated catalog, release, templates, grants and approvals a host would supply.
`tests/lab/conftest.py` turns it into local providers (SQLite stores, an in-memory broker, a
local files deployment) and fakes of the outside world (HTTPS, the model, Arras, a browser
sandbox, a mail outbox).

`tests/lab` checks that the lab declares every capability setting the host knows, that every
declaration parses, that it asks for every kind of permission and every risk class, that each
capability refuses to start until the operator binds it, that the whole lab is admitted once
every local provider is bound, that admission waits for approval, and that local default-allow
grants it.

## Next

These layers are not built yet, in order:

1. Add hooks, one operation per provider feature, and run them through the local host.
2. Run the same operations against the Databricks host once it admits hooks and capabilities.
3. List each provider feature in `docs/services.json` and fail the checks when one has no lab
   operation.
