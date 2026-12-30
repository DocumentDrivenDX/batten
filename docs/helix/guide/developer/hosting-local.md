<!-- helix:publish audience=developer page=hosting-local kind=explanation voice=onboarding budget=1600 reviewed=2026-12-30/evaluator-hosting-1/496cffa7fd3b04a4 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:feca230e4c1703db -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:ee1218586757a09d -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->
<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->

# Host a bundle locally
The required local pattern uses stubbed authentication with explicit fabricated actors and loopback-only access. Those actors pass through normal authorization checks; a missing actor is refused.

Truss and UMF table access share one PostgreSQL 18 pgserver instance. The composition root owns or borrows that instance once; each module borrows its binding. Shared hosting preserves table ownership and permission boundaries. Closing one borrower leaves the others usable.

Starting or reloading an application preserves records. Migration and reset are explicit operations. Local Tether execution uses a host-configured model API; see [platform integrations](integrations.md).

Fabricated identity is restricted to local hosting. A local configuration is not evidence of deployed identity or service behavior.

For a compiler-free local PostgreSQL install, use `batten tables-install BUNDLE`
with the pinned `umf-migration-runtime` wheel, which is attached to the UMF GitHub release.
It applies only `umf.prepared-table-migrations/2` plans, so prepare a `/1` plan again. Supply `--data DIRECTORY`,
`--prepared-migration FILE --artifact-sha256 A --binding FILE --binding-sha256 B
--approve-digest D`, and `--config FILE --config-sha256 C`.

The config contains
`configuration`, `people`, and `memberships`. The command checks the bundle's
exact source and writes a fresh database and installation reference. The
configured generated host can then use that reference when binding the table
runtime.

## Who may call an action

Operations are denied by default on every host that serves a prepared release: `batten run`,
the Databricks host and its jobs. Each action in the release's `umf.actions` must declare an
`authorization`:

| Declared | What the host does |
|---|---|
| `roles` | Only a caller holding one of the roles passes. Anyone else is refused before a hook runs |
| `policy` | The call reaches the worker, which decides |
| nothing | Every call is refused, and the worker never sees it |

The caller of a `roles` action can be a person, a local fixture actor, or the job's service principal.

The caller sees `denied`. To find the cause, read the host's log or the output of
`prepare_databricks_app.py`: each names every action that will be refused. The fix belongs to
the application: declare the authorization, export a new release, and have the operator prepare
it again and update the pinned digest. An operator cannot add a grant to a deployment.

## Re-admit a local bundle

Stop the local host and run `batten run BUNDLE --data STORE --readmit` with
the reviewed `--prepared-sha256`, `--postgres-install` and
`--postgres-install-sha256`. You can add tables, nullable
fields, links and choice lists on new fields, and values to an existing choice list. A new table starts
empty. A new required field needs a literal default.

Readmission refuses other changes to existing fields and rules, and computed defaults (CONTRACT-015).
Batten prints the generated DDL before applying it. It reserves 64 KiB of the worker's 4 MiB
message budget for operation inputs.

If readmission is killed, its disposable PostgreSQL cluster can remain in
a `batten-readmit-*` directory under your system's temporary directory.
After confirming the directory belongs to the stopped readmission, use
pgserver's PostgreSQL 18 `pg_ctl -D DIRECTORY/pgdata -m fast -w stop`
if the scratch server is still running. Then remove that temporary directory.

Use the scratch path here. Your application data is in the separate `--data`
directory.

## Run an app with an engine of your own

An application's logic can be a Python object in the host's process instead of a worker. You install it;
the bundle carries `prepared.json` (`umf.app.local-postgres/2`) and no `worker.mjs`:

```python
from batten.hosting.local.engine import main
from batten.umf_postgres.local.app_engine import AppAnswer, AppCall


class Engine:
    def __init__(self, definition):
        self.definition = definition

    def answer(self, call: AppCall) -> AppAnswer:
        if call.operation == "snapshot":
            return AppAnswer({"ok": True, "records": call.records})
        change = {"kind": "update", "record": "week", "key": "w1", "values": {"state": "sent"}}
        return AppAnswer({"ok": True}, [change])


main(Engine)
```

Run that program with the arguments of `batten run`, `--init` and `--readmit` included. Batten checks the
person and their roles, reads the rows, applies every change of the answer or none, and records the
receipt, in one transaction. Refuse a call with `AppAnswer({"ok": False, "code": "WEEK_CLOSED"})`.

The engine runs with the host's authority. An answer that takes over 10 seconds is not applied: its
transaction is ended, waiting writes go through, and the log says `the app engine has not answered ACTION`.
If the action never answers, its caller waits and it keeps one of the host's four concurrent calls. After
such a line, restart the host. It waits for the hung call when asked to stop, so kill it. Committed changes and receipts are kept. Then fix that action, or it
will hang again.

Local host only. Proposed in
[SD-050](../../02-design/solution-designs/SD-050-an-app-engine-in-the-hosts-process.md).

## Take larger requests in a bundled app

A bundled app takes operation request bodies up to 16 KiB. To take more, start it with
`batten run BUNDLE --max-request-bytes BYTES`, up to 1048576. The release cannot raise
the bound itself. Hooks get a message bound to match (four times the request bound, at
least 1 MiB).

The worker still takes at most 64 KiB of operation and inputs, because the
rest of its message is the snapshot. A larger call is refused as `invalid`
(`inputs_too_large`) unless a hook proceeds with smaller inputs. Send a large structure
as one JSON string. See CONTRACT-015.

The hooks of a bundled app are TypeScript modules run in a Node process, on the local host
only. They and the prepared worker are transitional:
[SD-037](../../02-design/solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md)
rules that no Node process runs on a host and withdraws them. Write new hooks in Python,
as operator-installed code that the deployment names. Do not build on bundled `.mjs` hooks.

## Keep agent sessions

Name a schema in `LocalApplication(agent_schema="batten_agent")` and install the `tether` extra of
`novirhyza-batten-local`. The sessions of your agents are then kept in the local PostgreSQL and
survive a restart. Without it they live in memory.

```python
await local.initialize()                     # once: the tables and the agent schema
await local.open()
store = local.agent_store
runtime = await AgentRuntime.open(..., binding=replace(binding, storage=store.storage))
api = mount_api(runtime, authenticator, origin=origin, store=store)
local.mount(api, drain=runtime.aclose)
```

- **Creating the schema.** `LocalRuntime.initialize` creates it with the other tables. For a data
  directory you already have, or after an upgrade of Tether, stop the host and call
  `await local.provision_agent_store()`. Running it again changes nothing.

  `open` never creates or
  migrates the schema: it refuses one that is missing or out of date. On Databricks no application
  code creates it: an operator runs `--provision` or `stores-migrate` with an identity of their own.
- **After a crash.** `store=` gives the local host the recovery of the Databricks host. A turn
  whose process was killed can be resumed. It becomes `interrupted` within about 30 seconds of its
  lease ending (a lease lasts 30 seconds), the next time the person uses the app.
- **When you revoke a person.** `local.identities.revoke(subject)` ends the session streams they
  have open in a page: at the next event, which they do not get, or at the next heartbeat (15
  seconds). This needs an authenticator that asks the host each time, as
  `HostAuthenticator(lambda request: local.identities.resolve(request.cookies.get("batten_local")))`
  does.

  It also stops a turn of theirs that is running, and a stream your own code reads with
  `runtime.client(actor).follow`. Both stop the next time the agent policy is asked: before each model and tool
  call and before streamed text is handed over.

  Text that was not handed over by then is never shown. Signing out does the same for what was started
  from that session. The audit record says `person_not_admitted`.

## Move files

Give one `Transfers` value to your hook and to the host: `LocalApplication.transfers`, or
`DatabricksBindings.transfers` on Databricks. The hook decides who
may move which object and returns a token; the host moves the bytes to or from the storage
resource you declared.

```python
from batten.asgi import Transfers

transfers = Transfers()


async def attach(call, context, proceed):
    token = await transfers.upload(
        call,
        resource="attachments",
        key=uuid4().hex,
        size_bytes=call.inputs["size"],
        media_type="application/pdf",
    )
    return OperationOutcome("succeeded", "", {"token": token})
```

The page sends the file with `fetch`: `PUT` to `api/transfers`, with the token in
`x-batten-transfer` and the same media type and size. For a download, the hook calls
`transfers.download` with a `filename`, and the page sends `POST` to the same address. A link
cannot carry the header, so read the response as a blob and save it.

A token works once, for that person's session, for 60 seconds. If an attempt fails, invoke the
operation again for a new one. An upload never replaces an object, so choose a fresh key, and
record the attachment in a second operation that finds the object with `stat`. `upload` and
`download` raise `ValueError` for an unusable value, `RuntimeError` when too many tokens are
pending and `StorageError` when the token store cannot answer.

The store's `max_chunk_bytes` must be at least 64 KiB for uploads.

**When the store cannot refuse to replace.** Unity Catalog Volumes cannot, so an `upload` token is
refused there when it is used. Let the host name the object instead:

```python
token, object_id = await transfers.upload_assigned(
    call, resource="attachments", size_bytes=call.inputs["size"], media_type="application/pdf",
)
```

Return the token and record the id. The id is not a storage key: pass it to
`transfers.download_assigned(call, object_id=...)`, or in a hook to
`context.assigned("attachments")`, which has `open_read`, `stat` and `delete` and cannot write. The
object is in a namespace, `.batten-assigned`, that only the host's upload route writes. `upload`,
`download` and `context.storage` refuse a key there, and a listing leaves it out.

Where the store can enforce create-only, the host still uses it, so declare the `create_only`
feature. On Volumes the write has no condition. There, that nothing is replaced rests on the
host-assigned name and the closed namespace, not on the store. A person or program that writes to
the volume outside Batten is not bound by it.

This is tested with a fake Files API only. The
Files API host that carries real Volumes traffic is an operator-configured destination that is
not address-checked; see [Export the audit record](hosting-audit.md#export-the-audit-record).

**On Databricks**, the standalone host serves `/api/transfers` and the embedded host serves
`transfers` under the path where you mount `batten.api`, both behind the request gate. List
`transfers` in the stores binding's `components` and run `stores-migrate`. Pending tokens are then
rows in the stores schema, so any instance can serve a token that another issued, and only one
does.

The release must declare the storage resource; with the `person` authority its bytes move
under the signed-in person's own token. A token belongs to the person, not to one browser session,
because the Apps proxy forwards no session. This is tested on local PostgreSQL and has not run on
a workspace.

## Give one operation more time

Set `timeout_seconds` on the `Operation`, and raise the operator's ceiling with
`LocalSettings.max_operation_seconds`. Without that ceiling an operation can only ask for less than
the host's default. A job has a ceiling of its own ([jobs](jobs.md#how-long-a-run-may-take)). A transfer runs under the limit of the operation that issued its token.
