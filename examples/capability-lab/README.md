# Capability lab

[capability-lab.settings.json](capability-lab.settings.json) declares one of everything an
application can ask a Batten host for: secrets and egress, scheduled jobs (cron and interval),
notifications, graph data, realtime channels, governed data, model aliases, vector search,
messaging (queue and topic), object storage, platform assets, a headless browser source, an ontology, a
service consumer, table commands run as the application, an identity directory, a pinned tool and asking about a person. It is pure declaration: no application code, no hooks, no credentials, all
names fabricated.

[capability-lab.operator.json](capability-lab.operator.json) is the operator's side, also data: the
fabricated catalog, release, templates, grants and approvals a host would supply.
`tests/lab/conftest.py` turns it into local providers (SQLite stores, an in-memory broker, a
local files deployment) and fakes of the outside world (HTTPS, the model, Arras, a browser
sandbox, a tool runner, a mail outbox).

`tests/lab` checks that the lab declares every capability setting the host knows, that every
declaration parses, that it asks for every kind of permission and every risk class, that each
capability refuses to start until the operator binds it, that the whole lab is admitted once
every local provider is bound, that admission waits for approval, and that local default-allow
grants it.

`tests/lab/test_lab_features.py` then uses each provider feature directly, through the context
the host builds for a scope: a secret, a connection with and without a secret, an ontology
read and invoke, a job and both kinds of schedule, a notification, graph writes with history,
a realtime publish, governed data, a model alias with structured output, vector search,
queue and topic messaging, object storage (conditional writes, ranges, listing, multipart; run against the local
provider and against the Volumes adapter over a fake Files API),
platform assets, a service binding, a browser render, the identity directory and a pinned tool run. Each call
is also checked in the audit frames. No hooks are involved.

## Next

These layers are not built yet, in order:

1. Run the same feature tests against the Databricks host once it admits capabilities.
2. Add hooks as a separate layer, calling the same features from application code.
3. List each provider feature in `docs/services.json` and fail the checks when one has no feature
   test.
