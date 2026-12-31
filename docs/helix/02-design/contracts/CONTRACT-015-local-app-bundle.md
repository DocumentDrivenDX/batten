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

A bundle is a UMF document plus declarations. It holds no program, and no host runs Node
([SD-037](../solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md)). Hooks are
Python code the operator installs and the deployment names; a host never takes hook code from a
bundle. An archive of the earlier `batten.bundle/2` format, which held a `worker.mjs`, is refused
with that reason.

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

`scripts/prepare_postgres_install.py` compiles the PostgreSQL statements into a plan. The local
prepared CLI takes it for `batten run --init`
through `--postgres-install` and `--postgres-install-sha256`. It checks the
operator-supplied file digest, the command's digest, and
the source digest before opening a database. Initializing an original UMF
source through the authoring path requires the `authoring` extra.

The optional native adapter initializes an isolated PostgreSQL store only
on explicit request, then runs the prepared statement as a restricted
database role. The host supplies the verified local actor and the adapter
returns exact declared business codes. The guard decision, write and
receipt share a transaction. Observe uses the same operation, actor, key
and inputs. Unqualified operations refuse before opening PostgreSQL.
