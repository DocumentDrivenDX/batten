---
ddx:
  id: SD-040
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-023
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: SD-034
      kind: informed_by
    - id: SD-035
      kind: informed_by
    - id: ADR-024
      kind: informed_by
    - id: ADR-025
      kind: informed_by
---

# SD-040: One release on two hosts and one database

**Status**: Proposed. Nothing in this record is built. It depends on SD-038 (a standalone host for
container platforms) and SD-039 (an OIDC sign-in verifier), which are designed beside it, and on
[SD-034](SD-034-people-admitted-by-invitation.md) and
[SD-035](SD-035-a-person-added-while-the-host-runs.md). It needs a change in UMF's signed identity
profile (section 5), carried by an ordinary UMF release once that change is reviewed and merged; the
owner tags it and is asked then. Batten is read at `24080727`, UMF at `umf-v0.10.24`. The standalone host
signs people only, never the batch identity and never a staff role (3.3, 3.4): that is the design, which
the owner sees at acceptance. Section 4 lists what a fully compromised standalone host could still do,
for the owner to accept or remove (section 10). Section 3.6 is the removal rule for SD-038 and SD-039 too.

## 1. The question

One release serves two kinds of people at the same time, on the same records: staff on the Databricks
App, and outside people on a standalone host. Both hosts use one PostgreSQL database. What is asked:

1. **Operation subsets.** Each host serves only the operations and roles declared for it. A call for any
   other operation is refused as not found. A third subset, for a detached entry point that runs the
   release without the outside host, is checked in CI.
2. **A signed identity per host.** Each host signs SD-035's identity value with its own key. The database
   accepts a host's signature only for that host's subjects, so a compromised standalone host cannot act
   as a staff person.
3. **One ledger and audit.** Both hosts write one audit record and one permission ledger.
4. **Removal and realtime across hosts.** A removal on either host acts on both at the next call. Realtime
   messages cross hosts.
5. **Migrations once.** Migrations run from one place, and both hosts check the version they run against.

## 2. What exists today

Paths are in `packages/batten-local/src/batten/`.

- **The stores are already shared by release.** The stores' scope is the release's artifact id
  (`hosting/databricks/_stores.py`, `store_family`). Audit, invitations, `people_seen`, settings and the
  realtime relay all key their rows by it. Two deployments of one release that name one stores schema
  already write one audit and one identity store. `stores-migrate` already takes several `--login`s, each
  made a member of the one runtime role.
- **Neither host migrates.** A host refuses to start when the installed table model's source digest is not
  its own ("startup never migrates", `umf_postgres/hosted_tables.py`), or when a store's migrations are
  missing or differ (`postgres/_source.py`). Operator commands migrate, in the locked operator profile
  ([ADR-025](../adr/ADR-025-operator-commands-run-in-a-locked-operator-profile.md)). The check is made at
  start only.
- **The realtime relay is a table, polled.** `PostgresRealtimeRelay` (`postgres/realtime.py`) writes each
  message to `realtime_events` under the scope and polls every 0.5 seconds; each instance skips its own
  origin. It ran between two Apps on one Lakebase database, observed by hand. A message to one person
  matches the subscriber's `Actor.subject`, which on the Databricks host is the login name, not the
  permanent id.
- **The shared person role has one signer.** UMF's `umf.signed-identity/0.1` names one
  `identityHostLogin` and an optional `identityBatchLogin`. Any active key verifies any value, of either
  kind, for any subject. Batten's start check compares `session_user` with the one login and logs one
  fingerprint. Audit frames carry the signed `subject` only.
- **Every host signs the batch identity.** The gate reads CONTRACT-035 entitlement rows as the batch
  identity on each call (`umf_postgres/entitlement_rows.py`), `context.batch_tables()` writes as it, and
  the host's start probe signs it. A valid batch value reads and writes every row.
- **Invited admissions are held 60 seconds in each process.** `InvitedDoor` (`hosting/invited/_door.py`)
  keeps an admission for `admission_seconds` and does not read the store again until then. A revocation
  written by one instance reaches another within that window, not at its next call.
- **Audit and the permission ledger are append-only.** `audit_events` and `permission_events` grant
  `INSERT` and `SELECT` only. Ledger events are signed with the ledger key, which the host holds.
- **Admissions are trusted as written.** `invitation_admissions` grants the runtime role `INSERT` and
  `UPDATE` and has no row rules. `InvitedDoor.admit` takes the role from the row, and takes `person_id` as the
  permanent id the host signs. Either host's invited door mints `invited:` ids (`invitations/_values.py`).
- **Every login gets every grant.** `stores-migrate` makes each `--login` a member of the one runtime role,
  and `provision_agent_schema` grants the agent schema to each login. `permission_heads` grants `INSERT` and
  `UPDATE`. The relay deletes old events from whichever instance publishes.
- **Realtime audiences are subjects.** An audience is `"everyone"` or a list of subjects
  (`hosting/databricks/_stores_binding.py`, `AudienceAccess`). There are no audience roles.

## 3. The design

### 3.1 Two prepared deployments, and what they share

One release yields two prepared deployments, one for each host kind (SD-038 puts `host.platform` in the
prepared deployment). They name the same release and the same stores schema, so they share a scope. Each
has its own subset (3.2), its own signer and key (3.3), its own database login, its own host material and
its own service principal (3.9). **Neither host is told anything about the other**: no address, key, login
or list of operations. A host never calls the other. They share the database, the workspace (jobs,
volumes, secret scopes, the model endpoint) and some secret values (3.9). The database is the boundary
between their people. The workspace grants in 3.9 are the boundary between their principals.

The standalone host serves no roster in the first release: a roster entry in its environment refuses the
start. Its only door is the invited door, so the `outside` signer's prefix is exactly what that door mints.

### 3.2 Operation subsets

**Declared in the application, chosen by the operator.** The application document gains `subsets`: a
map from a subset name to the operations, roles and realtime channels in it. The author knows which
operations belong to which entry point, and the application's CI checks it. The environment document
gains `subset`, one name from that map, which the operator chooses and the environment digest pins. An
environment can only pick a subset; it cannot add an operation, a role or a channel. An application that
declares no `subsets` is served whole, as today, and an environment that names a `subset` for it is
refused.

```json
"subsets": {
  "staff":    {"operations": ["…"], "roles": ["…"], "channels": ["…"]},
  "outside":  {"operations": ["…"], "roles": ["…"], "channels": ["…"]},
  "detached": {"operations": ["…"], "roles": ["…"], "channels": ["…"]}
}
```

At load, the host refuses a subset that names an operation, role or channel the release does not declare;
an operation that no role in the subset may call; or a job function, hook or `joined` operation outside
the subset. It also refuses an environment whose roster, `groupRoles`, invitation allowance or issuer roles
name a role outside the subset.

**Enforced in the one existing path.** The deployment loader cuts the release's operations, grants, hooks,
job functions and channels to the subset before anything is built from them. Every later part (the
operation registry, the gate, entitlements, the agent tools, the MCP surface, the realtime broker) sees
only the subset. A call for an operation outside it finds nothing. It gets the same not-found answer,
byte for byte, as an operation the release never declared, with the same audit. There is no second check
that could disagree with the first. A host deciding whether it serves an operation (SD-038) is a lookup in
that cut registry and nothing else.

**The third subset in CI.** The detached entry point is an ordinary Databricks deployment that picks the
`detached` subset, with one signer and no standalone host. Batten checks every declared subset when it
prepares a deployment, whichever subset that deployment picks, so a broken `detached` subset fails the
staff deployment's preparation too. For the application's own rules (for example, that no operation in
`detached` reads internal records), a read-only command prints each subset as the loader resolves it:
`batten-databricks subsets BUNDLE DIRECTORY --json`. The application's CI asserts its rules against that
output. Batten does not know what the application's records mean.

### 3.3 A signer per host

UMF's configuration replaces `identityHostLogin` and `identityBatchLogin` with a list of **signers**
(section 5). Each signer has a name, one or two logins, the kinds it may sign, the subject prefixes and
group prefixes it may sign for, and the in-app roles it may sign. Each key belongs to exactly one signer,
and no signer's prefix is a prefix of another signer's. For the release this record serves:

| Signer | Logins | Kinds | Subject prefixes | Group prefixes | Roles |
| --- | --- | --- | --- | --- | --- |
| `staff` | the App's password login (SD-035 5.2) | `person`, `batch` | `workspace-user:` | none | the `staff` subset's roles |
| `outside` | the standalone host's login | `person` | `invited:` | none | the roles its issuers may hold (SD-039's issuer per role) |

A compromised standalone host holds the `outside` key and the `outside` login only. A value it signs for
a `workspace-user:` subject, with a staff role, or as the batch identity does not verify, so every row rule
denies and every UMF call refuses. The `staff` key used on the `outside` login does not verify either.

The two prefixes do not overlap only because the staff deployment mints no `invited:` ids (3.5).

**Batten's part.**

- The environment names its `signer`, and a deployment's signer has the same name as its subset. At start
  the host checks that `session_user` is one of that signer's logins, and that its key verifies as that
  signer. The check is a probe that signs a reserved subject (the signer's first prefix and 32 zeros,
  which no person is ever given) and reads the verifying signer's name back from UMF (section 5). A key of
  another signer refuses the start with one line naming both signers. The start log names the signer, the
  key id and the fingerprint.
- A deployment may admit only subjects its signer may sign. A door whose ids its signer does not cover
  refuses the start. So does an invited door on a deployment whose signer does not list `invited:`, and a
  roster on the standalone host.
- Each audit frame of a table call carries `signer` beside `subject`, so a value can be traced to the host
  that signed it.
- `tables-migrate --install` takes one key target per signer (`--key SIGNER=TARGET`, where a target is a
  Databricks secret or a file readable by its owner only). It generates one key per signer, writes each only
  to its target and to UMF's key table, and prints only each signer's key id and fingerprint, as SD-035
  3.2 does for one key. Key changes take the signer: `--add-key SIGNER=TARGET` and `--remove-key KEY_ID`.
  Adding a login or a signer is `tables-migrate --signers`, a migration of the installation (section 5).
- Each host reads its key as it reads every other secret (`BATTEN_IDENTITY_KEY`, SD-038).
- Batten keeps one code path over a list of signers. A `0.1` installation is read as one signer with its
  logins, every kind, every prefix batten mints and every role. Nothing in an existing installation
  changes until the operator migrates it to `0.2`.

**The database login of the standalone host** is whatever SD-038 connects with, provided it passes UMF's
login checks: no superuser, row-security bypass, role creation or replication, and no path to a key
reader. If the service principal's Lakebase role passes them, it is used, and no password exists. If not,
the operator makes a password login as SD-035 5.2 does for the App, and SD-038's host reads that password
with its secret reader and mints nothing. The workspace run (section 8) finds out which.

### 3.4 The outside signer signs people only

A batch value reads every row, so a host that may sign one can read everything, whatever its people may
do. The `outside` signer therefore has the `person` kind only and no staff role. This is part of the
design, not a choice left open; without it a key per host protects nothing. On a host whose signer has no
`batch`:

- the gate reads CONTRACT-035 entitlement rows as the signed person. The host refuses to start unless the
  installed policy of the entitlement record lets the person role read rows whose `subject` is the signed
  subject. This is the one cost to the application: one read rule on its entitlement record. No groups
  are signed there, so rows for groups do not apply;
- a deployment that requires `batch_tables` is refused at load;
- the start probe of 3.3 signs a person, not the batch identity.

### 3.5 Admissions, and batch work caused by outside input

**One admitting door per shared installation with more than one signer.** Both hosts may issue
invitations: their operations call `context.invitations`, and both logins write `invitations` rows. A staff
person invites an outside person, and an outside person with an inviting role invites others, singly or by
a shared link. Every invitation is redeemed on the standalone host. The staff deployment's invited door is
off. When an installation names more than one signer, preparation refuses an invitation
allowance on any deployment whose signer does not list `invited:`. Only one signer may list it, because
prefixes do not overlap. So `invited:` belongs to the `outside` signer alone. The staff host admits only
workspace people, by roster and by group, as today, and it never reads `invitation_admissions`. A row that
the outside login writes cannot reach the staff host's door, because that door does not exist.

Each door also refuses a `person_id` it does not mint. The outside door accepts only `invited:` followed by
32 lower-case hexadecimal characters. It takes the role and the resource scope from the invitation the
admission names, not from the admission row. An admission admits nobody when its invitation does not
exist or is revoked, or when the invitation names a role outside the signer's roles or a role and scope
kind the release does not mark as invitable by an outside role (below).

**Invitable by an outside role.** SD-034's invitation declaration gains, for each role it lets people
invite to, whether an invitation to that role and scope kind may be written by an outside inviter
(`outside: true`). Staff roles and staff-only scope kinds are never so marked, and preparation refuses a
declaration that marks a role outside the `outside` subset's roles. An invitation the outside login writes
is checked against this mark by the outside host when written, and again by `joined` when used.

*The other form, both hosts admitting, is costed and not chosen.* Each door would have its own prefix.
Each admission row would record the signer that wrote it, set by a trigger from `session_user` against a
table of logins that only the operator writes. Each door would read only its own rows. That form costs about
4 days against about 2 for this one, and it renames the staff host's `invited:` ids. It returns if an
application needs staff admitted by invitation beside a second host.

**Grants for identity on the outside login:** `SELECT` and `INSERT` on `invitations`, and `UPDATE` of
`revoked_at` only; `SELECT` and `INSERT` on `invitation_admissions`, and `UPDATE` of `removed_at` only;
`INSERT` on `people_seen` (the first-admission write uses the row count instead of `RETURNING`, so it needs
no `SELECT`); `SELECT` and `INSERT` on `identity_removals` (3.6). It has nothing on `identity_pins`, and it
cannot change any other column. Outside people may revoke invitations and remove outside people, as the
application's operations allow; staff do the same from the App.

**Batch work caused by outside input.** One rule, the same in SD-038:

- The `outside` signer never signs the batch identity.
- The standalone host's service principal holds run rights only on the jobs its subset declares. When the
  subset declares none, it holds none. In the first release the only such job is `joined`. A job added under
  3.10's first shape follows the same rule: it takes only declared parameters, revalidates them, and never
  writes a staff role or a staff-only scope.
- The outside door triggers `joined` for an admission it has just written. It starts the job as its own
  service principal, with one parameter: the admission's id. The job runs on Databricks as the release's job
  identity and signs with the `staff` signer's batch key, which the standalone host cannot read (3.9).
- `joined` reads the admission by id, and the role, the resource scope and the field names from the
  invitation it names. It refuses an admission whose person id is not an `invited:` id, whose invitation is
  missing or revoked, whose role is not one of the `outside` signer's roles, or whose role and scope kind
  the release does not mark as invitable by an outside role when the invitation was written by the outside
  login. It knows which login wrote the invitation from the row's `login` column, which the database fills
  from `session_user` and no runtime role may set. Field values are the joiner's own input, and the
  application treats them as such. `joined` is idempotent per admission.

What outside input can still start: `joined`, for an outside identity, in any outside-invitable role, on
any scope of an outside-invitable kind. That is inherent in holding the `outside` key: a compromised
standalone host can place any outside person in any outside scope. It reaches no staff role and no
staff-only scope kind. This is listed in 4.1.

### 3.6 Removal acts on both hosts at the next call

This section is the removal rule for SD-038, SD-039 and this record.

The identity store gains an append-only table, `identity_removals (scope, seq, at)`, with `seq` generated
by the database. Every write that ends or narrows an admission inserts a row in the same transaction: an
admission removed, an invitation revoked, a role taken away. Those writes come from either host's
operations and from operator commands. On each admitted call the gate reads the scope's highest `seq` once,
from an index. When it has changed since its last read, the host drops every held admission and reads the
person's admissions again. Because the table is append-only, no login can set the value back to hide a
removal; the most a writer can do is insert rows, which only makes hosts read again. A removal is therefore
seen by both hosts at their next call. A session stream or an agent turn asks at its next event or 15-second
heartbeat (SD-022 3.5) and ends there.

This replaces the 60-second hold for invited people. Removal from a workspace group still takes up to 60
seconds, as the owner decided for SD-035 3.5. Only the Databricks host admits by group.

**The price** is one more read per admitted call. On the Databricks host it is one primary-key read inside
Apps. On the standalone host it is folded into SD-039's per-request session read, one statement over
Lakebase's public path, so it adds no round trip there.

### 3.7 Realtime across hosts

The relay already crosses hosts: both write and poll `realtime_events` under one scope, and each host's
broker delivers to its own subscribers after its own access check. The delivery itself is a scripted check.
Four changes go with it:

- **Channels follow the subset.** A host serves only the channels its subset lists. `"everyone"` in an
  audience means everyone this host admits. A staff channel that is not in the `outside` subset never
  reaches an outside person, whatever its audience. Audiences do not gain roles. A channel that crosses
  hosts is in both subsets, and its audience lists permanent ids of either signer, for example a presenter
  on the App and the people following on the standalone host. Each host checks the same list for its own
  subscribers.
- **Relayed rows name their writer.** `realtime_events` gains `login`, with a default of `session_user`.
  Neither runtime role may insert that column. A host delivers a row written by another login only on a
  channel that is in that login's signer's subset as well as its own. The signer's name is the subset's
  name, and UMF's installation metadata maps logins to signers. A forged event on a staff-only channel is
  therefore never delivered.
- **Only the staff host purges.** The outside role has no `DELETE` on `realtime_events` or
  `realtime_windows`, so it cannot drop other hosts' events.
- **A person is addressed by permanent id** on a shared installation, on both hosts (below).

**What permanent ids do to an application already on the Databricks host.** Today a subscriber on the
Databricks host is held by its `Actor.subject`, the login name (`user:<address>`), which the other host
never sees. The change applies to a deployment of a shared installation, the only kind that can have a
second host. A per-person installation or a prepared worker keeps login names, unchanged. On a shared
installation:

- `publish(..., to=...)` takes a permanent id. A `to` that is not one is refused with `invalid_request` (`to`)
  instead of silently reaching nobody;
- an environment whose realtime audiences name a `user:` subject is refused at load, with the message
  "realtime audiences on a shared installation name permanent ids, not `user:` logins". Otherwise those
  audiences would deny everyone on them without a sound;
- a person-scoped channel needs the identity store on every host that serves it.

An application that addresses people by a stored login name must change to the permanent id before it is
served by the batten release that ships this slice. On a shared installation the permanent id is what
owner columns already hold, and the context gains the caller's own permanent id in the same slice. Audit
actors, settings, transfers and pins keep their present subjects. No deployed application is known to be
affected. The one shared installation that has run was a workspace run, since deleted, and the example
application is per-person. The change goes in the changelog of the release that ships it, and CONTRACT-023
says that `to` and audience subjects are permanent ids on a shared installation.

### 3.8 Migrations once, and the version both hosts run against

Migrations run only from operator commands in the operator profile, as today. Neither host kind migrates.

Both hosts already check at start (section 2). With two hosts, one may still be running the old release
after the operator migrates for the new one. The read of 3.6 therefore also reads the installed table
model's source digest, in the same statement. A host whose release has a different digest answers every
call with the uniform `503` (`unavailable`) and fails readiness until it is deployed again with the new
release. The upgrade order is: migrate, then deploy both hosts. Additive store migrations do not stop a
running host, as today.

**The price.** This changes today's single-host behaviour too. Every table-model migration becomes an
outage on each host, from the migration's commit until that host's new deployment takes traffic. On Apps
a deployment took about 30 seconds in SD-035's run. On the standalone host it is SD-038's rollout time. The
operator deploys both hosts straight after migrating, so expect under a minute to a few minutes. Today the
old host instead keeps serving against a model it was not built for.

### 3.9 Grants, secrets and principals per host

**Stores grants for the outside login.** `stores-migrate` takes the standalone host's login as
`--person-only-login`, run with the standalone host's deployment. It makes the login a member of a second
runtime role, granted only the components that deployment lists, with these grants:

| Component | Outside role's grants | Why |
| --- | --- | --- |
| `audit` | `INSERT` on `audit_events` | It appends its own frames and reads none |
| `identity` | As in 3.5 | One admitting door; no pins; only the revoke and remove columns may change |
| `permissions` | `SELECT` on `permission_events` and `permission_heads` | It verifies the grants it relies on and writes none |
| `realtime` | `SELECT`, `INSERT` on `realtime_events` except `login`; `SELECT`, `INSERT`, `UPDATE` on `realtime_heads` and `realtime_windows` | It publishes and polls; only the staff host purges |
| `settings`, `transfers`, `notify` | The first role's grants, only if listed | The first release lists none of them for the outside subset |
| `messaging`, `vector`, `model`, `services`, `platform` | Refused at load for a person-only deployment | Any of them would let it read or forge staff-side data |
| agent schema, graph store | Never granted | Staff conversations and graphs are never reachable from it |

Stores grants gain columns (`Grant` with a column list) for `realtime_events`, `invitations` and
`invitation_admissions`. `invitations` gains a `login` column filled from `session_user`, as
`realtime_events` does. Both roles get the same column grants on those columns, so nobody can set `login`.

**Secrets each host holds.** SD-038 3.6 points to this table.

| Secret | Databricks host | Standalone host |
| --- | --- | --- |
| Identity key | the `staff` signer's | the `outside` signer's |
| Database login | the App's password login | its service principal's role, or its own password login (3.3) |
| `BATTEN_HOST_MATERIAL` (cursor and saved-result secrets) | its own | its own, different value; cursors and saved results are used on the host that issued them |
| Ledger key (`BATTEN_LEDGER_KEY`) | yes: it writes the ledger | yes, read only: it verifies realtime channel and capability grants (CONTRACT-027). It can compute an event but cannot write one |
| Service principal credential | the App's own principal (platform) | its own principal's secret |
| Sign-in client secret | none | SD-039's |
| Notification credentials | its own, if listed | none in the first release |
| The release's job identity and its batch key | in the job's secret scope | none |

**The standalone host's service principal** is its own principal, not the App's or the jobs'. It holds:
`CAN_USE` on the Lakebase project and a role on the release's database only, with no `CAN_MANAGE` (that
would make it `databricks_superuser` and a key reader); run rights on the jobs of 3.5 and no others; and no
read on any secret scope, so it cannot reach the staff key, the ledger key's staff copy, the staff host
material or the job's batch key. It is granted volumes only if its subset uses files, and the model endpoint
only if its subset uses a model. The first release grants neither. The workspace run checks each grant.

### 3.10 A hook on the standalone host that must read more than its caller may

**Open in part: the application's list of such hooks is expected; the mechanism below does not depend on
it.** Some operations of an outside subset need a result that the caller's own rows cannot give. Examples
are an aggregate over many people's answers, or a lookup through an index that people may not read. On
the Databricks host such hooks use the batch identity. The `outside` signer may not sign it (3.4), and that
rule stays: with it, a separate key protects nothing. Three shapes are weighed.

1. **Computed on the staff side into rows the outside roles may read.** A job, or staff-side batch work,
   computes the aggregate or the index entries and writes them into tables whose rules let the outside roles
   read them. The outside host may start such a job only if its subset declares it (3.5). It passes only
   declared parameters, and the job revalidates them. Batten adds nothing: jobs, `batch_tables` and the rule
   of 3.5 exist or are designed here. The cost is the application's, and the result is late. A Databricks job
   takes from about ten seconds to a minute to start, so this fits a view refreshed on change, not a lookup
   in a sign-in path. **What a compromised standalone host gains:** nothing beyond the computed rows, which
   outside people may read anyway, and the right to start those jobs.
2. **A narrow service identity that the outside signer may sign.** The release declares a service, for
   example `aggregates`. The model's rules name it table by table, as an audience distinct from people and
   from batch. The `outside` signer lists the services it may sign. UMF would add a third kind, `service`,
   whose subject is the service's name, a `services` member per signer, a `service(<name>)` audience in row
   rules, and their conformance. That changes the value's kinds, so it belongs in `0.2` or waits for `0.3`.
   Batten would add service declarations in the release, `context.service_tables(name)` limited to the hooks
   that declare it, and audit of each use. The cost is about 3 to 4 UMF days and 2 to 3 batten days.
   **What a compromised standalone host gains:** everything the service may read, in every scope, at once.
   For an aggregate hook that is every respondent's raw answers across every client, not the aggregate.
   That is more than the outside key alone gives.
3. **Computed in the database.** The model declares an aggregate read that runs with the owner's rights and
   returns only the aggregate. It is a function the person role may call, with its thresholds in the model.
   A compromised host then gains only what the function returns. This needs a new UMF construct, declared
   aggregate reads, about 4 to 6 UMF days. It is the narrowest shape, but it is not in UMF's plans.

**Decided:** shape 1 is the mechanism for the first release. It is the only one that gives a compromised
standalone host nothing beyond what outside people may read, and it needs no new batten or UMF mechanism.
Shape 2 is not offered: its reach is wider than the case it serves. Shape 3 is the better long-term answer
for aggregates and goes to UMF as a request. When the application's list arrives, each hook is mapped to
shape 1, or the record says why it cannot be. A hook that cannot be served by shape 1 is served on the App
instead, and is not in the outside subset.

## 4. What it does not cover

### 4.1 What a fully compromised standalone host can still do

Assume an attacker runs code in the standalone host's process and holds everything it holds (3.9). It never
holds a staff person's token, the `staff` key, the `staff` login, the batch key or a secret scope. After the
design above, each item is marked **reading**, **forging** or **denying service**.

| # | What it can do | Kind |
| --- | --- | --- |
| 1 | Act in the application tables as any outside person, with any role its issuers may hold, across every resource scope. That is the host's own job; the database stops it at staff subjects, staff roles and the batch identity | forging (within outside people) |
| 2 | Write invitations and admissions for any outside identity, in any outside-invitable role, on any scope of an outside-invitable kind, past the email check and use limit, and run `joined` for them (3.5). It cannot reach a staff role or a staff-only scope kind | forging (within outside people and scopes) |
| 3 | Read every invitation: inviter, invitee address, role and scope; not the secret, which is hashed | reading |
| 3a | Revoke any invitation, staff-written ones included, and remove any outside person | denying service |
| 3b | Insert removal rows so that every host drops its held admissions on every call | denying service |
| 4 | Insert `people_seen` rows for any subject, staff included. A staff person's first-admission audit row is then not written; access is not affected | forging (audit) |
| 5 | Append audit rows that name any actor. It cannot read, change or delete audit rows | forging (audit) |
| 6 | Read the permission ledger: every request and decision | reading |
| 7 | Read every realtime event for its 30 seconds, staff-only channels included | reading |
| 8 | Insert realtime events on the channels both subsets serve, to anybody on them, which staff screens receive | forging (shared channels only) |
| 9 | Fill realtime send windows or move a head, so that realtime sends are refused (`backpressure`) | denying service |
| 10 | See who is connected, and as which subject (`application_name` in `pg_stat_activity`), without the query text | reading |
| 11 | Use the shared database's compute and connections until staff calls slow down or fail | denying service |
| 12 | Start `joined` as often as it likes; the job is idempotent but costs compute | denying service |

**Closed by the design, and how.** Staff impersonation through forged admissions (one admitting door,
3.5). Overlapping prefixes (UMF's install check, section 5). Batch work beyond `joined`, and `joined` with a
role or scope the outside host chose (3.5). Changing an invitation's role, scope or inviter (column grants: only `revoked_at` and `removed_at` change).
Pins (no grant). Hiding a removal (append-only removal rows). Reading
the audit (`INSERT` only). The ledger's events and heads (`SELECT` only). Forged events on staff-only
channels, and deleting events (the writer column, no `DELETE`). Messaging, vector, model, services and
platform (refused for a person-only deployment). Agent and graph stores (never granted). Host material
(one per host). Secret scopes, jobs other than `joined`, `CAN_MANAGE`, volumes and the model (3.9). Staff
tokens: they are held in the App's process only (`TokenVault`) and never written to a store. Outside
people's sessions are SD-039's and add nothing beyond item 1.

Settings, transfers and notifications are not listed for the outside subset in the first release. If a
later subset lists one, its rows come back into this table first.

Removing items 3 to 10 (3a and 3b included) needs row rules on the stores by host: invitations, the audit, `people_seen`, the
ledger and realtime limited to each host's own rows and channels, and the database's statistics hidden.
That is the 4 to 6 days in section 10. Items 1, 2, 11 and 12 stay with any split: the first two are the
standalone host's job, and the last two need limits per login on the database.

### 4.2 Other limits

- **Platform administrators can read every key.** On Lakebase, members of `databricks_superuser` can read
  both keys and sign as anybody (SD-035 5.1). Nothing here changes that.
- **Realtime messages are hints.** Item 8 means an application should treat a realtime message as a reason
  to read again, never as data to trust.

## 5. What UMF changes: `umf.signed-identity/0.2`

This section is written so that it can be handed to UMF as it stands. It extends CONTRACT-087. Everything
not said here is unchanged from `0.1`.

**Configuration.** `identitySigners` replaces `identityHostLogin` and `identityBatchLogin`.

| Member of a signer | Rule |
| --- | --- |
| `name` | `[a-z0-9_-]{1,32}`, unique in the installation |
| `logins` | 1 or 2 exact login names, each with today's login checks. No login belongs to two signers |
| `kinds` | A non-empty subset of `person` and `batch` |
| `subjectPrefixes` | 1 to 16 non-empty strings of at most 64 UTF-8 bytes; empty when `kinds` is `[batch]` |
| `groupPrefixes` | 0 to 16 such strings; `[]` means the signer signs no groups |
| `roles` | Names from `applicationRoles`, or `["*"]` for every role; `[]` when `kinds` is `[batch]` |

There are 1 to 8 signers. At most one signer may sign `batch`; a batch-only signer counts toward that limit,
so a separate batch login is a signer of its own with `kinds: ["batch"]`. **Install and inspection refuse
with `identity-signer-overlap`** when any subject prefix of one signer is a prefix of any subject prefix of
another signer (equal strings included), and the same for group prefixes.

**Keys.** `umf_identity_keys` gains `signer`, the signer's name. One or two keys are active per signer. Key
commands take the signer. Removing a signer's key refuses every value it signed.

**Verification.** Today's steps 1 to 6 are unchanged. Step 7 becomes: find the signer of the key that
verified, then require:

- the session user is one of that signer's logins (`wrong-signer-login`);
- the value's kind is in its `kinds` (`wrong-signer-kind`);
- for a `person` value: the subject starts with one of its `subjectPrefixes` (`wrong-signer-subject`), every
  role is in its `roles` (`wrong-signer-role`), and every group starts with one of its `groupPrefixes`
  (`wrong-signer-group`);
- a `batch` value is checked against `kinds` only. Its roles and groups are already empty by the value's
  rules, and its subject is the batch subject, which no prefix governs.

Rule functions keep their behaviour: any refusal is no access. The causes are checked in the order listed.

**The signer's name.** A new function, `umf_identity_signer()`, executable by `personRole` and `batchRole`.
It verifies the current value as the session function does, raises `28000` on refusal, and returns the
verifying signer's name. `umf_identity_session(expected)` keeps its result shape in both profiles, so rules
and sessions compiled for `0.1` are not affected.

**Changes to an installed configuration are migrations, not new installations,** under the exclusive
lifecycle lock:

- adding a login to a signer, adding a signer, and removing a login or a signer (with its keys) are each
  one migration of the configuration and the key table. Each runs every login and overlap check again and
  changes no bundle head;
- migrating a `0.1` installation to `0.2` is one such migration. It makes one signer from
  `identityHostLogin` with `kinds` `person` and `batch`, or `person` alone with a second, batch-only signer
  from `identityBatchLogin` when one is named. The signer's subject prefixes are given by the operator, its
  roles are `["*"]`, its groups `[]`, and the active keys are assigned to it. The value's format does not
  change, so values signed before the migration verify after it until they expire.

This closes UMF issue 335 for installations already deployed: an operator migrates to `0.2` and adds a
second login to the signer. A third host is a signer added the same way.

**Profile.** The value's format does not change; the configuration does, so it is `0.2`. A `0.1`
installation keeps working unchanged until it is migrated.

**Conformance additions:** every new cause through the session and as no access through direct SQL; the
overlap check, including equal prefixes and one prefix inside another; a value signed by one signer's key
on another signer's login; a `batch` value from a person-only signer; each configuration migration, with
values signed before it; and the `0.1` to `0.2` migration.

**It needs a UMF release** (and its `umf-migration-runtime` asset, ADR-025 decision 2) before batten can use
it. It rides an ordinary UMF release once the change is reviewed and merged. No release is cut only to move
batten's pin. The owner tags it and is asked then. UMF's side is about 5 to 7 days: configuration and its
migrations, codegen of the functions, install and inspection checks, signer key commands, fixed examples
and the conformance list. It is scheduled with UMF's other work after this record is accepted.

## 6. Seams with SD-038 and SD-039

- **SD-038** puts `host.platform` in the prepared deployment, and this record adds `subset` and `signer`
  there. Both host kinds load a deployment with one loader and serve it through one gate and one cut
  registry. The standalone host reads `BATTEN_IDENTITY_KEY` with its secret reader, has its own host
  material, holds the secrets in 3.9's table, connects with one login for the tables and the stores, and
  never migrates. Its service principal holds only the grants in 3.9, and runs only the jobs in 3.5.
- **SD-039** gives the host `(issuer, subject)`. The host maps it to an actor through SD-034's admissions,
  whose permanent id is `invited:<32 hex>`, the `outside` signer's one prefix. Each registered issuer lists
  the roles its people may hold, and those roles are the signer's roles. SD-039's session read carries 3.6's
  epoch read in the same statement. The standalone host holds no person token. Its sessions tables are
  granted to the outside login only.
- **Removal** is 3.6 for all three records.
- **Migrations.** Slice 3 here (`identity_removals`) and SD-039's slice 3 both add migrations to the `identity` store component.
  Whichever merges first takes the next number, and the other renumbers on rebase.
- **Locks.** Slice 4's UMF bump changes every lock profile, including the container profile from SD-038
  slice 2. It comes after that slice and after the lock pull requests in flight (296 and 299).

## 7. Acceptance

In CI, in the native job on pgserver PostgreSQL 18, two hosts on one database, each with its own subset,
signer, key, login and host material:

1. **Subset refusal.** An operation in the release but outside a host's subset answers exactly as an
   undeclared operation does, on each host. `batten-databricks subsets` prints each subset. A subset that
   names an undeclared operation or channel is refused when any deployment is prepared.
2. **A forged cross-host signature is refused by the database.** On the outside login, with the outside
   key, three values each read no rows by direct SQL and are refused by the session: one for a
   `workspace-user:` subject, one with a staff role, and one of kind `batch`. The staff key used on the
   outside login is refused. A host started with the other host's key refuses to start.
3. **A forged admission aimed at the staff door admits nobody.** The outside login writes an
   `invitation_admissions` row with a `workspace-user:` person id, a staff role and a real staff user id.
   The staff host does not admit by it, signs nothing new for it, and that staff person's role is
   unchanged. The outside door refuses the same row. A staff deployment with an invitation allowance in a
   two-signer installation is refused at preparation. `joined` started on that row refuses it. An
   invitation the outside login writes for a staff role, or for a scope kind not marked invitable by an
   outside role, is refused when written and again by `joined`.
4. **Removal on one host acts on the other at the next call.** An outside person removed by a staff
   operation is refused on the standalone host at their next call, and their open stream ends at the next
   heartbeat.
5. **Realtime crosses hosts** in both directions, on a channel both subsets serve. A message to one person
   reaches only them. An event the outside login inserts on a staff-only channel is not delivered.
   `"everyone"` on a staff-only channel reaches no outside person.
6. **Migrations run once.** The operator command migrates, and neither host migrates at start. A host whose
   release differs from the installed model refuses to start. A running one answers `503` after the
   migration until it is deployed again.

Also tested:

- the outside login's grants are exactly those in 3.9;
- a person-only deployment that lists messaging is refused;
- an environment with a `user:` audience on a shared installation is refused;
- a roster on the standalone host refuses the start;
- audit frames name the signer;
- a `0.1` installation serves as before.

Until SD-038's host exists, the second host in these tests is a second Databricks host deployment with its
own subset, signer and login. When it exists, the same tests run with one host of each kind.

## 8. What only a workspace can prove

On the dev workspace, with a scratch Lakebase project deleted afterwards:

- whether the standalone host's service principal role passes UMF's login checks, or a password login is
  needed;
- that the platform's event triggers leave the signer columns, the column grant and the second runtime
  role as the checks expect;
- that the standalone host's principal holds exactly 3.9's grants: no secret scope, no `CAN_MANAGE`, run
  rights on `joined` only;
- removal and realtime between an App and a host outside Apps, on Lakebase's public path, with their real
  latency and the per-call cost;
- an upgrade: migrate, then each host answering `503` until it is deployed, with the time measured.

A host on a container platform behind its own hostname is the subject of SD-038's own run. This record's
run can use SD-038's host from any machine on the public path, as the host experiments did.

## 9. Slices

| Slice | Content | Needs | Days |
| --- | --- | --- | --- |
| 0 | This record | — | 1 |
| 1 | Subsets with channels: the documents, the loader's cut, refusals, `subsets` command, acceptance 1 | acceptance of this record | 2.5 to 3.5 |
| 2 | Two-host test harness on one database (two Databricks deployments); relay check; permanent ids, `user:` audience refusal, the writer column and delivery rule (3.7); acceptance 5 | slice 1 | 3 to 3.5 |
| 3 | Removal and version across hosts (3.6, 3.8): `identity_removals`, the per-call read, `503` on a changed model; acceptance 4 and 6 | slice 2 | 2 to 3 |
| U | UMF `0.2` (section 5), in an ordinary UMF release | this record accepted; the owner's tag | UMF 5 to 7 |
| 4 | Signers in batten (3.3): UMF bump, start check and probe, `signer` in audit, per-signer keys and `--signers` in `tables-migrate`; acceptance 2 | U; SD-038 slice 2; lock pull requests 296 and 299 | 3 to 4 |
| 5 | Person-only signer, one admitting door and the outside role (3.4, 3.5, 3.9): entitlement reads as the person, `joined` from the invitation, column grants, `--person-only-login`, host material per host, the outside-invitable mark; acceptance 3 | slice 4 | 4.5 to 5.5 |
| 6 | The same tests with SD-038's host as the second host | slice 5, SD-038, SD-039 | 1 |
| 7 | The workspace run (section 8) | slice 6 | 2 |

Batten: 19 to 23.5 days, against 15 to 19 before. The difference is the admissions fix with the
outside-invitable mark (about 2 days),
grants per component with column grants (about 1.5), channels in subsets and the writer column (about 1),
and host material per host (about 0.25). UMF: 5 to 7 days, against 4 to 6, for group prefixes and the
configuration migrations. Slices 1 to 3 need nothing from UMF, SD-038 or SD-039 and can start once this
record is accepted. After SD-038 and SD-039 land, slices 6 and 7 remain: about 3 days.

**Shared ground.** Slice 4 moves UMF's version, which changes every host lock under `hosting/locks/`,
`scripts/host_locks.py`'s output and the ADR digest tables. It is announced before it starts.

## 10. Decisions for the owner at acceptance

**Decided in this record; the owner sees them at acceptance.**

- The outside signer signs people only, never the batch identity, and never a staff role (3.4).
- Batch work caused by outside input is limited by the rule in 3.5. The standalone host's principal runs
  only the jobs its subset declares; in the first release that is `joined` alone. `joined` takes role and
  scope from the invitation, and refuses staff roles and every role or scope kind the release does not mark
  as invitable by an outside role.
- One admitting door per installation with more than one signer (3.5).

**The owner's word at release time.** The UMF tag for `0.2`, on an ordinary UMF release (section 5).

**The one question.** Accept the items left in table 4.1 for the first release? With the grants per component
of 3.9, a fully compromised standalone host can still:

- read invitations, the permission ledger, 30 seconds of realtime, and who is connected;
- forge audit rows, first admissions that hide a staff person's first-admission audit row, and realtime
  messages on channels both hosts serve;
- place any outside person in any outside-invitable role and scope, which holding the outside key gives
  anyway;
- deny service by revoking invitations, removing outside people, and through realtime windows, removal
  rows, `joined` and the shared database.

It cannot act as a staff person or the batch identity, admit anybody to the staff host, forge an approval,
read or change the audit, or reach staff tokens, agent sessions, secret scopes or other jobs.

- **Option 1, accept:** the cost is in the slices above.
- **Option 2, split the stores by host with row rules:** about 4 to 6 more days. It removes items 3 to 10
  and leaves 1, 2, 11 and 12.

Recommendation: accept for the first release, with applications treating realtime messages as hints, and
split the stores if outside hosts multiply.
