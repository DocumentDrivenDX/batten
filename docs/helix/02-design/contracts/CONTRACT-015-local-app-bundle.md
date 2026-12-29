---
ddx:
  id: CONTRACT-015
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: CONTRACT-012
      kind: informed_by
    - id: CONTRACT-014
      kind: informed_by
  schemas:
    - id: batten.bundle
      version: "1"
      title: Batten application bundle
      path: docs/helix/02-design/schemas/bundle.schema.json
      schemaFormat: json-schema
---

# CONTRACT-015: Batten application bundle

The `.bab` bundle is Batten's ZIP archive format for releasing an exact
portable UMF document and any prepared artifacts it ships with. UMF owns
application records, tables, row policies and commands. The bundle manifest
identifies the release and pins its contents. Separate deployment documents
under CONTRACT-014 select the host and bind environment-specific identity,
data, providers and policy to the release.

**End state ([SD-037](../solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md)).**
A bundle is a UMF document plus declarations, and the host interprets it in Python. The
prepared worker (`prepared.json`, `worker.mjs`, the worker members of `batten.bundle/2`)
and bundled hook modules (`hooks/<operation>.mjs`) are removed from this contract. No Node
process runs on any host. Hooks are Python code the operator installs and the deployment
names; a deployed host never takes hook code from a bundle. The sections marked
transitional below describe code that still ships. They stay true until that code is
removed, and nothing new is to be built on them.

Local PostgreSQL is the first execution target. Its runner chooses a built-in
local fixture profile and takes its port and data directory from the operator.
Additional targets qualify preparation profiles and admit the same portable
application bytes through their own host and environment bindings.

## Bundle and admission

The bundle schema defines manifest.json. The archive also carries
application.umf.json as a plain UTF-8 file. The manifest pins the SHA-256 of
that file's original bytes and its UMF document ID. Hash and check both
before constructing the host. The runner reads both members in memory and
does not extract paths. Reject extra or duplicate entries, encrypted entries,
unsupported compression, malformed Unicode, and unsupported vocabularies.
The ZIP file and total uncompressed size are each bounded to 4 MiB. The
manifest cannot select code, a provider, a native database identity or a
filesystem destination.

The first runner supports UMF core 0.10.0 and umf.tables 0.1.0
(postgresql18/0.1), one module, one table, and non-batch read and insert
commands. The existing UMF compiler checks native semantics at explicit local
initialization. The provider owns parameter interpretation, row authority
and receipts. Batten exposes the declared command IDs through its standard
host operation boundary. Inserts require stable caller keys and transactional
replay. Unknown relevant semantics refuse.

`batten.tables.execution.TableExecution` adapts an operator-selected
`TablePort` and the admitted operation inventory to the host execution contract.
It uses the same invocation key for execution and observation. A mutation
requires a key. An unconfirmed mutation is uncertain and an unconfirmed read is
unavailable. Hosts may reuse this adapter with any provider that implements the
port and the table result envelope.

### Authorization of table operations

The manifest of a `batten.bundle/1` release may hold `authorization`, a map from a declared table
operation to `{"kind": "roles", "roles": [...]}`. Only a caller who holds one of the roles passes. An
operation with no entry is refused for everyone, and an absent or empty map allows nothing. A
`policy` entry, an empty role list and an operation the model does not declare refuse the release.
The map is in the manifest because the application's owner publishes that and the operator pins the
bundle by digest: an operator cannot add a grant to a deployment.

The Databricks hosts read it when they serve installed UMF tables (CONTRACT-001). They accept
several tables and the kinds read, insert, update and delete. The local runner above does not read
it and refuses a manifest that holds it.

### An application's own operations

Instead of `authorization`, the manifest of a `batten.bundle/1` release may hold `operations`
([SD-012](../solution-designs/SD-012-application-operations-on-databricks.md)): a list of
`{id, mutation, roles, timeout_seconds?, attributes?, resource?, job?}`, the operations that the application's
own code answers. `roles` is required, and an empty list allows nobody. `job: true` lets the
application's batch actor run the operation as a job function, if it also holds one of the roles; a
job for any other operation is refused. The model's table commands
are then not operations: a call that names one is refused as undeclared, even when the caller holds
every role. Only the application's code reaches them, as the person who called, under UMF's row
rules. A manifest with both members is refused. So is an id that starts with `tables.`, which is
how the table port names its commands.

With `operations`, the manifest may also hold `entitlements`, the settings of
[CONTRACT-035](CONTRACT-035-resource-entitlements.md). An operation that names a `resource` needs
them, and a kind's `resolve` is one of the operations. The host reads the rows from the installed
tables as the application's batch role. The Databricks hosts read both members; the local runner
above refuses them.

## Lifecycle and verification

The optional local package supplies `batten run FILE`. Startup requires an
initialized local store that matches the exact UMF source. The operator may
pass `--init` to explicitly initialize a fresh store before starting.
Ordinary startup never applies a migration. The default server listens on
loopback with the existing local stub identity. Use `--operation ID` for
a single invocation using the same host, identity and PostgreSQL provider.
Input values use the UMF table command wire. Headless apps need no UI assets
or procedural handlers.

Verify a declared insert and readback against native PostgreSQL, receipt
recovery with the same invocation key, and rejection of a bad digest before
database initialization. The implementation belongs in the optional local
composition package. The portable Batten contracts and runtime do not
import UMF, a native provider or this bundle reader.

## Prepared local commands

Use the .bab extension for the ZIP. With an explicit prepared provider,
the ZIP still contains only the original UMF source and its manifest.
The operator separately selects a trusted, digest-pinned PostgreSQL
command artifact. The artifact binds the precise original application
digest and admitted operation. It supplies the generated statement, the
physical UMF schema projection, and a fabricated local actor and seed
profile. It is native deployment input and must be trusted as code.
A document in the ZIP cannot choose or install that input.

Databricks Apps preparation emits `postgres-install.json` using the
`novirhyza-batten-local[authoring]` build environment. The approved
application composition pins the file by digest. The file binds the
PostgreSQL statements to the bundle manifest and the original application
source digests. Provisioning applies the approved statements with the
deployment-owned database connection. The prepared hosting runtime
uses the base wheel and can start without the authoring dependencies.

The local prepared CLI accepts that same plan for `batten run --init`
through `--postgres-install` and `--postgres-install-sha256`. It checks the
operator-supplied file digest, the command or bundle manifest digest, and
the source digest before opening a database. Initializing an original UMF
source through the authoring path requires the `authoring` extra.

The optional native adapter initializes an isolated PostgreSQL store only
on explicit request, then runs the prepared statement as a restricted
database role. The host supplies the verified local actor and the adapter
returns exact declared business codes. The guard decision, write and
receipt share a transaction. Observe uses the same operation, actor, key
and inputs. Unqualified operations refuse before opening PostgreSQL.

### Bundled application worker

**Transitional.** SD-037 removes the prepared worker. This section describes the code
until it is removed.

An application archive may use the separate `batten.bundle/2` manifest. Its
portable application member retains its original bytes and digest. The
manifest adds a digest-pinned `prepared.json` and `worker.mjs`. The local
runner admits `umf.app.local-postgres/1`, whose preparation identifies the
app, table and action inventory, and local sample identity and clock.
Application semantics belong to the worker's vocabulary. An execution target
must qualify the preparation profile before it admits the prepared artifacts.

The host serves up to four calls at once, as the plain local host does. Each call is
its own transaction on its own connection. A write takes the store's advisory lock before
its SERIALIZABLE transaction begins, so a write that waits runs on a snapshot taken after
the write it waited for committed; reads are read-only. Native PostgreSQL tests run
overlapping writes: several writers updating one row, and a retry of a key still in flight.

The operator authorizes the exact prepared contract at explicit local
initialization. An embedded digest detects corruption but does not authorize
code. Later startup compares the admitted preparation and worker digests
against the local store. A mismatched archive refuses before process execution.
The worker is executable code from the trusted compiler. It receives a bounded
snapshot and returns a read result or a typed row change. The host identity,
PostgreSQL connection, SQL statement construction, transaction, and receipts
stay with the native adapter. Neither the portable source nor browser input can
select an executable or database principal.

SD-006 designs several row changes and staged messages in one action transaction ([SD-006](../solution-designs/SD-006-multirow-actions-and-transactional-messages.md); first slice built in PR 36, not yet merged).

The prepared map names each executable member and its SHA-256. With a renderer,
the map also pins both app.js and app.css. They are served as same-origin
static assets. The renderer receives a projection of the portable app with
sample rows removed. It obtains record data from the actor-scoped snapshot
operation. The original UMF member is retained for compilation and hashing.

For first use, pass --init, the independently reviewed SHA-256 of
manifest.json via --prepared-sha256, and the approved install plan via
--postgres-install with its digest in --postgres-install-sha256. The local store records that admission.
Afterward, batten run FILE starts the app on loopback using the installed
admission. Stop the running host before re-admission. Use `--readmit` with the
new manifest's reviewed digest and the approved PostgreSQL install plan and its
digest. The host prints the generated DDL, including literal defaults and grants,
before applying it. The reviewed manifest also authorizes the incoming worker
and its application access rules. Batten does not compare the behavior of two
workers. A build may keep the tables unchanged or add a nullable field or a
required field with a literal storage default. Re-admission refuses new tables
and changes to existing fields, types, keys or database rules. Refusals identify
the affected table and field when applicable.

Bundled stores have no deployed UMF migration history or installation
reference. Batten interprets the supported install statements in a disposable
PostgreSQL cluster with no application data. It generates the additions from
that catalog and runs them on the store as its non-login application owner.
Batten checks that the original rows and their version marks are unchanged
and that the incoming worker's snapshot fits the 1,000-row-per-table and 4 MiB
limits, with 64 KiB reserved for operation inputs. A write that would cross
either limit rolls back.

DDL and the incoming release pin commit in one PostgreSQL transaction.
Re-admission refuses an open store, including when an older host opened it.
Both legacy file pins are retired so older Batten versions refuse to start
or re-admit a database-managed store. The current Batten also refuses the
older bundle after a schema upgrade. To return to the earlier schema, restore
a pre-upgrade backup.

Bundled worker execution is limited to this explicitly trusted local profile and, as
transitional code under SD-037, the Databricks host's prepared worker.

### Hooks and capabilities in a bundled app

**Transitional.** SD-037 removes bundled hook modules and withdraws SD-007. This section
describes the local host's code until it is removed. Bundled `.mjs` hooks run on the
local host and will not be admitted anywhere else.

A prepared inventory may also carry TypeScript hook modules (SD-007), one per
operation as `hooks/<operation>.mjs`, and `capabilities.json`, the capability
settings the app declares (the same shape as an application's requirement
settings). They are members like any other: the manifest pins each by SHA-256, so
the operator admits them with the manifest digest at initialization, as it admits
the worker. No other member names are accepted, and neither may appear without a
prepared worker.

The local host builds each hook with `node_hook` from the admitted bytes and wraps
the worker with them. Hooks need a Node that denies the network to the hook (25 or
later); `--allow-ungated-network` is a local-development opt-in for Node 22.13 or later,
without egress containment at the process boundary. A hook naming an operation the app
does not declare refuses start. The host binds each declared storage resource to a local
object store under the app's store (`storage/<resource>`), and secrets and connections
from the operator's profile layers (`--profile`, repeatable; later wins). It fills a declared
`directory` from the release's fixture actors (CONTRACT-036); TypeScript hooks cannot call it
yet. A resource name must be a valid storage resource name (never a path) and names may not
differ only by case; both are checked before any directory is named. Any other declared capability
refuses start.

`capabilities.json` may also hold `audit`, the attribute slots of each action (CONTRACT-001).
It may also hold `entitlements` and `resources`, who may act on which record (CONTRACT-035). None
of these is a capability or needs a binding. A deployed Databricks host never takes hook code
from a bundle: it refuses a release that carries hook modules or capability settings, and admits
one whose `capabilities.json` holds only these. It runs the operator's Python hooks, which the
deployment descriptor names by operation.

#### Reads a hook answers

`capabilities.json` may also hold `reads`: operations with no worker action that the
release's own hook answers. Each read is keyed by its operation id and declares only who
may call it:

```json
{
  "storage": [{"interface": "batten.storage.objects/1", "resource": "definitions",
               "operations": ["read", "stat", "list", "write"], "features": ["create_only"],
               "concurrency_domain": "adapter_managed"}],
  "reads": {
    "open_app": {"authorization": {"kind": "roles", "roles": ["owner", "editor", "viewer"]}}
  }
}
```

The release then carries `hooks/open_app.mjs`. The declaration lives here, not in
`prepared.json`: the prepared inventory is the compiler's record of the UMF actions, and a
read has none. `audit` may name a read as it names an action.

- A read is `Operation(id, mutation=False)`. It needs no idempotency key, a deadline is
  `unavailable`, never `uncertain`, and audit records it as a read.
- A read must declare `authorization` with `roles`, and at least one role. A read with no
  `authorization`, with a `policy` (only the worker can decide one, and a read never
  reaches the worker), or with an empty role list refuses start. A fixture identity may call
  a read only when it holds one of its roles; anyone else is `denied` before the hook runs.
- A read with no `hooks/<id>.mjs`, or whose id is `snapshot` or a worker action's id,
  refuses start.
- In a read, `proceed()` runs nothing. It answers `invalid` with code `no_action`, and
  the hook decides what to return.
- A read's stores only read: `read`, `stat` and `list` work as in any hook; `write`,
  `delete` and uploads are refused with `denied` before the provider is reached. `jobs` is
  refused with `permission_denied`.
- A read's connections only get. A request with any other method is refused with
  `method_not_allowed` before anything is sent, also where the connection declares it. A
  service that takes its queries as a `POST` is called from an action, not a read.
- A read may also use secrets and the directory, where the host gives them to a hook. Every
  other capability is refused, including one a later version adds, until this list names it.
- The role check is the only gate before the hook. The worker never sees the call, so UMF's
  row rules don't apply: which records the caller may see is for the hook to decide.
- A read is never `uncertain`, because nothing it can reach changes anything. A hook failure, before or after a `proceed`, is
  `unavailable` (`hook_failed`), and an `uncertain` outcome the hook returns is reported
  as `unavailable`.

A deployed Databricks host refuses a release that declares reads.

Everything that can refuse the release (storage names, profile, hooks, composition) runs
before the store is admitted to it: a refused release preserves the admitted digest,
and a `--init` that cannot finish removes the store it made. Storage directories are made
only by `--init` and `--readmit`; an ordinary start refuses a missing one rather than
opening an empty store. `--profile`, `--allow-ungated-network` and `--max-request-bytes`
are refused on a plain bundle and with `--prepared`. The HTTP route opens a scope per call when the app has
hooks, and `--operation` runs its call in a scope of its own. A failed hook's stderr is
never logged; it reaches only an explicit `observe` callback.
A deployment host that does not admit bundled hooks or capability settings refuses a
release that carries them.

### Request size in a bundled app

**Transitional** where it describes hook messages and the worker's message.

Three bounds lie on the path of a call, and the operator sets the first:

| Bound | Default | Set by |
| --- | --- | --- |
| HTTP request body | 16384 bytes | `--max-request-bytes BYTES`, from 16384 to 1048576 |
| Hook `start` message (and every other hook message) | 1 MiB | four times the request bound, never less than 1 MiB |
| Operation and inputs in the worker's message | 64 KiB | fixed: the reserve the store keeps free of rows |

The release cannot raise any of them. A body over the request bound is HTTP 400
`invalid` and is not parsed. The hook bound follows the request bound because the
`start` message carries the inputs as ASCII JSON, where a string can grow to three times
its bytes in the body. A call whose `start` message is still over the hook bound (an
`--operation` call has no body bound) is `invalid` (`inputs_too_large`), and no hook
process runs.

The worker's message is its snapshot plus the call. Admission and every write keep the
snapshot under 4 MiB less 64 KiB, so the worker refuses a call whose operation and
inputs (JSON, as the worker's message carries them) exceed 64 KiB: `invalid`
(`inputs_too_large`, HTTP 400), before the store is read. A larger call therefore
needs a hook that proceeds with smaller inputs: for example, one that stores the
large value through its declared storage, or that turns a batch of edits into the
rows it writes. A hook that proceeds with the caller's inputs unchanged gets the
worker's refusal. The host's own input bound (16384 values, 8 MiB of text) applies
as before, so a large structure is best sent as one JSON string.

The plain local host's file transfer route (single-use tokens) is not served by a
bundled app.
