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

For first use, pass --init and the independently reviewed SHA-256 of
manifest.json via --prepared-sha256. The local store records that admission.
Afterward, batten run FILE starts the app on loopback using the installed
admission. A changed manifest requires a separate local initialization, or
re-admission: `--readmit` with the new manifest's reviewed digest admits it on the
existing store when its table deployment is unchanged. Initialization records the
deployment's SHA-256 beside the store (`tables.sha256`); re-admission compares the new
release's deployment with it and refuses any change, since a local store has no
migrations. The store keeps its rows, and later starts use the new digest.
Bundled worker execution is limited to this explicitly trusted local profile.
