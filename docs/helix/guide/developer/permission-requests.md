# Permission requests

Providers: [`batten.permissions.sqlite`](provider-permissions-sqlite.md), [`batten.postgres.permissions`](provider-postgres-permissions.md). This page is the guide to using the capability; each provider page is the reference for its constructor, settings and limits.

`batten.permissions` implements [CONTRACT-027](../../02-design/contracts/CONTRACT-027-permission-requests.md).
An application's manifest only asks. A ledger records the ask, who agreed, and when it stopped
being true, and the host admits the application and checks each call against it.

## Flow

```python
from batten.capabilities import HostCapabilities, PermissionBindingConfig, permission_drafts
from batten.permissions import Approver, Ledger
from batten.permissions.sqlite import SqliteEventStore

ledger = Ledger(SqliteEventStore(path))

# 1. At deploy: persist what the manifest asks for. Idempotent; dropped asks are withdrawn.
drafts = permission_drafts(settings)            # e.g. egress/host/api.example.com (external)
requests = await ledger.submit("review-queue", "r2", artifact_sha256, drafts,
                               requested_by="author", authors=["author"])

# 2. Approvers decide. They see the diff against the previous revision.
for item in await ledger.pending(Approver("ops", frozenset({"operator"}))):
    item.request.key, item.request.params, item.previous, item.version
await ledger.decide(request_id, "approve", approver, decision_id="d-1",
                    expected_version=1, conditions={"methods": ["GET"]})

# 3. Start the host with the grants as they now stand.
grants = await ledger.grants("review-queue", "r2")
caps = HostCapabilities(gate, observations, settings, ...,
                        permissions=PermissionBindingConfig(ledger, "review-queue", "r2", grants))
```

`HostCapabilities` refuses with `permission_pending`, `permission_denied`, `permission_revoked` or
`permission_expired` while a required permission is not approved. Optional ones that are not
approved leave the feature off. With no `permissions=` the host behaves as before.

## What is a permission

Each declaration maps to a key `<capability>/<kind>/<id>` and a risk class: `egress/host/<host>`
and `egress/public/<connection>` (external), `secrets/send/<purpose>@<host>`, `egress/person/<audience>@<host>` and `secrets/use/<purpose>` (credential),
`model/alias/<id>`, `governed/table/<id>`, `platform/requirement/<id>`, `graph/write/<graph>`,
`ontology/read/<module>`, `ontology/invoke/<action>`, `directory/read/<grant>`,
`services/consumer/<consumer>` and `people/read/roster` (data),
`notify/channel/<id>` (external), `jobs/run-as/<function>` (standing), and
`realtime/channel/<id>`, `messaging/resource/<id>`, `vector/resource/<id>`,
`graph/resource/<graph>` (routine).

## Rules

- **No self-approval.** The requester and the listed authors cannot decide.
  On the Databricks host the authors are in the environment document, which preparation writes
  from `--authors` (comma-separated principals) or, with none, from the explicit `--no-authors`;
  preparation refuses to run with neither and prints the authors, or that the control is off,
  next to the digest. The host reads them from the approved document, so they are the same for an
  App, for a job and for an application that passes its own `DatabricksBindings`, and the
  bindings cannot name others. `BATTEN_MANIFEST_AUTHORS` is no longer read: a host that finds it
  set refuses to start. They are compared without letter case, and the host records each author as
  written. **An author entry must be a well-formed principal**: `user:` in lower case, then a name
  with no white space or control character, at most 128 characters in all, each person once. On a
  Databricks host the name is the person's sign-in address as the workspace gives it. A bare
  address, `User:`, a service principal or any other entry that is not of that form is refused at
  preparation and at start, and named, because such an author would match nobody and switch the
  stop off. **An empty list (`--no-authors`) turns the stop off for that deployment**; it is for
  one person rehearsing, and a standing deployment names its authors. The list is fixed when a
  revision's requests are first submitted, so a deployment that submitted with an empty list must
  publish a new release revision to record authors; changing the authors later changes nothing
  for the revision already submitted, and the host logs a warning at start when the configured
  authors are not the ones recorded for its revision.
- **Permission principals are compared without letter case.** This holds for the permission
  ledger, the approvers file or table, and the `permissions` commands: the stop above, the count of
  different approvers and the match against the approvers table treat `user:Ana@x` and `user:ana@x`
  as one person. Nothing stored is rewritten and the subject an application receives is unchanged.
  Two things stay exact: the principals of the environment document (CONTRACT-014), and the
  comparison of the forwarded email with the workspace login (SD-022). `permissions approve --as`
  and the other commands take the same form as an author entry. An application can check and
  compare its own lists with the same rule: `batten.permissions.principal_problem(text)` returns
  `None` for a well-formed principal and otherwise says what is wrong, and
  `batten.permissions.fold_principal(text)` returns the form to compare.
- **Roles.** `operator` decides most; `owner:<key prefix>` decides data it owns; `credential`
  needs two different approvers, each holding `operator` or `secret-owner` (two operators suffice).
- **Exact and narrowing.** A decision covers the request's exact parameters and artifact digest.
  `conditions` can only reduce a request, and only where the host enforces them at use time:
  `columns` on a governed table and `methods` on an egress host; a condition on any other field
  is refused as `invalid_request`.
- **Idempotent.** The same `decision_id` returns the original result. A stale `expected_version`
  is `approval_conflict`.
- **Envelopes.** `add_envelope(id, pattern, "approve" | "deny", operator)`. `approve` never covers
  credentials; `deny` cannot be overridden.
- **New revisions.** Identical grants carry forward only with `carry=True`, and not when a grant
  narrows a field no check enforces; a widened ask is a new
  request and `pending` shows the previous grant. Expiry defaults to 90 days for external,
  credential and standing permissions.
- **Revocation.** `revoke(grant_id, reason, approver)` ends a grant; every use-time check reads the
  ledger at its current version, and an unreadable ledger is a refusal.

## Local default allow

On a developer machine, approving every request by hand gets in the way. `default_allow` submits
what the manifest asks for and approves all of it as `local-default`:

```python
ledger = Ledger(SqliteEventStore(path), LOCAL_POLICY)
grants = await default_allow(
    ledger, "review-queue", "r1", artifact_sha256, permission_drafts(settings)
)
binding = PermissionBindingConfig(ledger, "review-queue", "r1", grants)
```

Every decision is in the log under `local-default` with the note "default allow: not reviewed",
so the record shows nothing was reviewed. Use-time checks and revocation work as usual. It is
idempotent and approves a new revision's requests on the next call. `LOCAL_POLICY` lets one
`local-default` approval stand for a credential and sets no expiry; a ledger built with the
normal policy refuses `default_allow`, and the `local-default` approver cannot decide there.
Do not use it on a shared or deployed host.

The local host turns it on from a profile layer (`load_profile`), using an absolute ledger path:

```json
{"permissions": {"mode": "default-allow", "ledger": "/home/me/.batten/ledger.sqlite3"}}
```

`bind_permissions(profile, artifact, settings, browser_hosts)` then runs `default_allow` for the
artifact (`browser_hosts` maps each bound browser source to its hosts, and may be left out when no
source is bound) and returns the `PermissionBindingConfig` to pass as `LocalApplication.permissions`, logging one
warning that requests were approved without review. A profile without a `permissions` section
binds no ledger, as before. `default-allow` is the only mode a profile accepts; a reviewed ledger
is bound in code. The Databricks host does not read profiles.

## What the host enforces

Egress hosts and secret-to-host pairs come only from approved grants, so an operator binding cannot
widen them and a granted method set narrows the connection. Vector, messaging, realtime,
notification, model, governed and platform-asset calls check the ledger on every call. So do the
others that carry a key. Each egress request checks `egress/host/<host>` and, when it sends a secret,
`secrets/send/<purpose>@<host>`, before anything reaches the wire. Each public fetch checks
`egress/public/<connection>`, whose approved `per_minute` may be lowered as a condition. Resolving a secret checks
`secrets/use/<purpose>`. Starting, reading or cancelling a job checks `jobs/run-as/<function>`, and
the local supervisor asks the same question before each schedule firing, so a revoked grant suspends
the schedule. A graph's reads check `graph/resource/<graph>` and `graph:apply` checks
`graph/write/<graph>`; ontology reads and invocations check their module or action; `services:use`
checks the declared consumer. Each is a separate request, so revoking one leaves the others.

At start, every host in a browser source's binding, with any path prefix, must be in the `hosts` of
the approved `browser/source/<id>` grant; otherwise the host refuses with `permission_denied`. A
grant may list more hosts than the binding. Submit the drafts with
`permission_drafts(settings, browser_hosts)`. A host list that is changed and then changed back
within one revision may need a new revision, because a terminal request is not reopened.

## Approving on a deployed host

A deployed host refuses a release while a required permission is pending, so approval cannot live
in that release. Two operator paths share the ledger the host uses
(`batten.postgres.permissions`, keyed by `BATTEN_LEDGER_KEY`):

```sh
export BATTEN_DATABASE_URL=...   # TLS, a role `stores-migrate` was given with --login
export BATTEN_LEDGER_KEY=...
export BATTEN_ENVIRONMENT_SHA256=... BATTEN_POSTGRES_RESOURCE=...   # as every operator command
batten-databricks permissions list BUNDLE DEPLOYMENT --status pending
batten-databricks permissions approve BUNDLE DEPLOYMENT <request id or prefix> --as user:ana@example.com
batten-databricks permissions reject  BUNDLE DEPLOYMENT <request id> --as user:ana@example.com --note "why"
batten-databricks permissions revoke  BUNDLE DEPLOYMENT <grant or request id> --as user:ana@example.com --reason "why"
batten-databricks permissions check BUNDLE DEPLOYMENT --manifest permissions.json --application <id> --resource <r>
batten-databricks permissions orphans BUNDLE DEPLOYMENT --live-applications live.json   # a JSON list of application ids
batten-databricks permissions prune BUNDLE DEPLOYMENT --application <id> --as user:ana@example.com --reason "removed"
```

Every subcommand takes the two deployment documents, and none runs against a database they do not
name: see [the installation marker](hosting-lakebase.md#the-installation-marker). A refusal names
`installation_unmarked` or `installation_mismatch` and the field that differs.

`--schema` and `--ledger` select the store schema and ledger name. `--as` names the person acting,
who holds the `operator` role for the command, so the ledger's rules still hold: nobody approves a
request the host submitted or they wrote (set `authors`, see `DatabricksBindings`), a credential
needs two different people, and a decision names the version it saw. `orphans` lists applications
that hold pending requests or live grants but are not in the list you give; `prune` withdraws their
pending requests and revokes their grants, by explicit command only, because one ledger can serve
several applications and hosts.

### Approving the requests of one release

`approve-release` approves the pending requests of one release whose keys you expect, each through
the same decision `approve` makes, so every ledger rule and every ledger event is the same as
approving them one by one:

```sh
python -P -m batten.hosting.databricks permissions approve-release BUNDLE DEPLOYMENT \
  --as user:ana@example.com --expect permissions.json [--resource R] [--note TEXT] [--dry-run]
```

- **The release** is the application id and revision of the deployment documents, admitted as the
  other operator commands admit them (`BATTEN_ENVIRONMENT_SHA256`, `BATTEN_POSTGRES_RESOURCE`, the
  `databricks-operator` profile). The caller cannot name another application or revision.
- **`--expect`** is the list of keys you agreed to, in the format `check --manifest` reads
  (`{"requests": [{"key": ...}]}`, with `<resource>` filled from `--resource`). Keys are exact. Only a
  pending request of this release whose key is listed is approved.
- **One JSON line per pending request of this release**, printed as it is decided: `approved`;
  `left`, with the reason `not_expected`, `needs_second_approver` or `not_attempted` (after a
  failure); or `failed`, with the refusal's code.
- **`needs_second_approver`** means a credential whose ledger already holds an approval by this
  `--as`, or one that needs another one: a second, different `--as` value must run it.
- **Expected keys not pending.** An expected key whose request is denied, revoked, expired or
  withdrawn has a line with that status and the reason `ended`. An expected key the release did not
  request has a `not_requested` line, and the run exits 1: a release that asks for less than the list
  you reviewed leaves the run incomplete. The pending, expected requests are still approved before the exit.
- **The summary line** comes last. It counts the expected requests that were already approved, the expected keys
  that were not requested (`not_requested`), and the pending requests of other applications and revisions (`other_pending`). Those requests are not
  listed and never touched.
- **It stops at the first failed approval.** What was approved before it stays approved and has
  already been printed; the rest are `not_attempted`. An error inside the run, such as a ledger
  that stops answering, is a `failed` line followed by the summary.
- **Exit status** is 0 only when the release has requests and none of them is left pending, failed
  or ended and every expected key was requested. Exit 1 when nothing is found, when a request is left,
  failed or ended, or when an expected key was not requested. A refused
  command exits 2: bad arguments, or documents that do not admit.
- **`--dry-run`** decides nothing. Where the real run would refuse `--as` as the requester or an
  author, it prints `failed` with `approval_self`. Where a credential would still need another
  approver after this one, counted from the policy and the ledger's decisions, it prints `left` with
  `needs_second_approver`. Everything else is `would_approve`. It does not check three things: deny envelopes;
  decisions made by others between the dry run and the real run; and the ledger's refusal of an
  approval when an earlier approval carries a condition the request's key does not enforce. So a dry
  run that exits 0 does not promise that the real run will.
- **The database.** The command connects through the deployment's data binding (`BATTEN_DATABASE_URL`
  for a DSN binding) and, before it reads or writes anything, compares the documents with the
  database's installation marker: the resource, the database name, the store schema (`--schema`), the
  ledger (`--ledger`) and the release. A connection string to another installation is refused with
  `installation_mismatch` and the field, and a database that holds no marker with
  `installation_unmarked` (see [the installation marker](hosting-lakebase.md#the-installation-marker)).
  `BATTEN_DATABASE_URL` still names the role that connects, so that role needs read access to the
  marker: give it to `stores-migrate` as a `--login`. The ledger's integrity values are still
  checked when it is read, so a ledger key that differs is refused as well.

Option names are written in full: `--a` for `--as` is refused, on this command and on every other `batten`, `batten-databricks` and `batten-approval` command and in `scripts/prepare_databricks_app.py`.

`--as` is taken as given, as for `approve`: nothing ties it to whoever runs the command, and the
ledger refuses it only when it is the requester or one of the release's `authors`.

`list --unenforced` prints only approved grants that narrow a field no check enforces, such as
`timeout_ms` on an egress host recorded by an earlier version; each row names the fields in
`unenforced`, as `GET /api/grants` does. Calls are not held to the narrowed value. Nothing changes these grants automatically: revoke one that should not stand, and
submit a new revision to have it reviewed again.

```sh
batten-databricks permissions list BUNDLE DEPLOYMENT --unenforced --application <id>
batten-databricks permissions revoke BUNDLE DEPLOYMENT <grant id> --as user:ana@example.com --reason "narrowing not enforced"
```

A release that stages messages in an action's transaction asks for two routine permissions per
declared messaging resource: `messaging/resource/<resource>` and `messaging/stage/<resource>`
(the latter only when the declared requirement lists the `stage` operation). The host checks the
stage permission once per resource before an action runs: a revoked or expired grant refuses the
call (`permission_revoked`, `permission_expired`) and a ledger that cannot be read refuses it as
`unavailable`; no receipt, row or message is written. The deployment example lists both keys in
`examples/time-tracker/databricks/permissions.json`.

`batten.asgi.approval.approval_app(ledger, identify, roles, origin)` is the portable approval app:
`GET /api/requests` (what the signed-in approver may decide), `GET /api/grants`, `POST
/api/requests/{id}/decide`, `POST /api/grants/{id}/revoke`, `GET /api/verify` and one page. The
subject comes from `identify` and the roles from a `RoleSource` (`StaticRoles`); the request body
cannot name either. A mutation needs the app's own `Origin` and a JSON body. A person who is not in
the role table gets one `403`. On Databricks, `batten.hosting.databricks.approval` runs it as its own
app from a static table of people and roles pinned by SHA-256, with the forwarded-user headers as
identity (see `examples/permission-approval/databricks`). On Lakebase the same file names the
endpoint, and the app asks for a fresh password on every new connection. The app uses the default policy; give it
the policy a host with custom rules uses. A job run reads the ledger when it starts, so a revoked
required grant stops the next run; a run already in flight is not stopped.

## The log

Events are appended with a hash chain: `ledger.verify()` recomputes it, `ledger.events()` exports it.
A ledger whose events do not match the chain is refused on load (`ledger_unavailable`).
`SqliteEventStore` writes with `BEGIN IMMEDIATE` and a last-sequence check, so concurrent writers
cannot fork history. Nothing is deleted.

## Not built

Approver notifications, workspace-group roles, a history view and the grant ID in audit frames. The
approval app and CLI ran on a Databricks workspace against Lakebase on 2026-12-09 (a request approved and another revoked through each; see the inventory), with one one-hour Lakebase credential. The app can now renew it when the approvers file names the endpoint; that was tested against an imitation of Lakebase, not on a workspace. The `permissions` command still takes a DSN. The profile section is the only way to
switch on default-allow; the host's command line has no flag for it and a deployed host refuses it.
Platform plan approval and service `may_bind` stay separate: they are operator actions on the
platform and the catalog, not requests an application makes, and the application never calls them.
