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

**Status**: Accepted by the owner on 2026-12-25, as it stands, for the first release. Nothing in this
record is built. It depends on SD-038 (a host for
container platforms, the container host) and SD-039 (an OIDC sign-in verifier), which are designed beside it, and on
[SD-034](SD-034-people-admitted-by-invitation.md) and
[SD-035](SD-035-a-person-added-while-the-host-runs.md). It needs a change in UMF's signed identity
profile (section 5), carried by an ordinary UMF release once that change is reviewed and merged; the
owner tags it and is asked then. Batten is read at `24080727`, UMF at `umf-v0.10.24`. The container host
signs people only, never the batch identity (3.3, 3.4): that is the design, which
the owner accepted. Section 4 lists what a fully compromised container host could still do, which the
owner accepted for the first release (section 10). Section 3.6 is the removal rule for SD-038 and SD-039 too, and all three call its table the removals
table.

## 1. The question

One release serves two kinds of people at the same time, on the same records: staff on the Databricks
App, and outside people on a container host. Both hosts use one PostgreSQL database. What is asked:

1. **Operation subsets.** Each host serves only the operations and roles declared for it. A call for any
   other operation is refused as not found. A third subset, for a detached entry point that runs the
   release without the outside host, is checked in CI.
2. **A signed identity per host.** Each host signs SD-035's identity value with its own key. The database
   accepts a host's signature only for that host's subjects, so a compromised container host cannot act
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

The container host serves no roster in the first release: a roster entry in its environment refuses the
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
`detached` subset, with one signer and no container host. Batten checks every declared subset when it
prepares a deployment, whichever subset that deployment picks, so a broken `detached` subset fails the
staff deployment's preparation too. For the application's own rules (for example, that no operation in
`detached` reads internal records), a read-only command prints each subset as the loader resolves it:
`batten-databricks subsets BUNDLE DIRECTORY --json`. The application's CI asserts its rules against that
output. Batten does not know what the application's records mean.

### 3.3 A signer per host

A UMF `0.2` installation keeps a list of **signers** beside its keys (section 5), in place of
`identityHostLogin` and `identityBatchLogin`. Each signer has a name, one or two logins, the kinds it may
sign, the subject prefixes it may sign for, and the in-app roles it may sign. Each key belongs to exactly one
signer, and no signer's prefix is a prefix of another signer's. For the release this record serves:

| Signer | Logins | Kinds | Subject prefixes | Roles |
| --- | --- | --- | --- | --- |
| `staff` | the App's own role, with no stored password (3.3) | `person`, `batch` | `workspace-user:` | `["*"]` |
| `outside` | the container host's service principal's role (3.3) | `person` | `invited:` | the roles its issuers may hold (SD-039's issuer per role) |

A compromised container host holds the `outside` key and the `outside` login only. A value it signs for
a `workspace-user:` subject or as the batch identity does not verify, so every row rule denies and every
UMF call refuses. The `staff` key used on the `outside` login does not verify either. A value naming a
role outside the `outside` signer's roles does not verify, but no row rule reads roles today, so in the
database that bound only turns a value into no access; it protects something once UMF's role rules exist.

The two prefixes do not overlap only because the staff deployment mints no `invited:` ids (3.5).

A human who uses both sides, as staff through Databricks and as an outside person through the invitation
sign-in, has two ids, one `workspace-user:` and one `invited:`. A link (SD-042) joins sign-ins under one
permanent id within one signer's prefix only, and no link crosses signers, because no id may be signable by
both keys. Records that are theirs on one side are not theirs on the other.

**Batten's part.**

- The environment names its `signer`, and a deployment's signer has the same name as its subset. At start
  the host signs a probe for a reserved subject (the signer's first prefix and 32 zeros, which no person is
  ever given) and calls `umf_identity_signer()` (section 5). UMF verifies it, including that
  `session_user` is one of the verifying signer's logins, and returns that signer's name; a different
  name, or a refusal, refuses the start with one line naming both. No function gives a runtime role the
  signer list. The start log names the signer, the key id and the fingerprint.
- UMF checks logins at installation, at a signer change and at inspection, not when a host starts, and a
  deploy runs no inspection. So batten's start check (`signing.observe_head`, one refusal table for both
  hosts) also checks its own login against UMF's login rule. The rule exists once, as a pure UMF operation
  over catalog facts (section 5). The host reads the facts: `pg_roles`, `pg_auth_members` with its options,
  and the privilege answers on the key and signer tables for the login and for each role it reaches. It
  reads only the catalog and takes no lifecycle
  or table lock. It passes them to that operation with the kinds it expects, and maps the answer. Batten
  holds no SQL copy of the rule. The host cannot read the signer table, so the kinds it expects come from
  the deployment: a person-only deployment (3.4) expects `personRole` alone, and the staff deployment
  expects `personRole` and `batchRole`. The probe above then confirms the signer's name. UMF's four answers
  (`cannot-log-in`, `privileged`, `reaches-identity-tables`, `wrong-roles`, section 5) map one to one, in
  that order, to these refusals in that table, with a test for each:

  | Refusal | When |
  | --- | --- |
  | `login-cannot-log-in` | `session_user` cannot log in |
  | `login-privileged` | it, or a role it reaches, has superuser, row-security bypass, role creation or replication |
  | `login-reaches-identity-tables` | it, or a role it reaches, is a key reader or may read or change the key or signer table |
  | `login-wrong-roles` | its memberships are not exactly the expected runtime roles, or any is held with INHERIT or ADMIN, or without SET |

  The operator runs inspection after changing roles.
- The host's signer refuses to sign a `0.2` value that carries any group, before signing, so the failure
  shows in the host and not as a `28000` from the database.
- A deployment may admit only subjects its signer may sign. A door whose ids its signer does not cover
  refuses the start. So does an invited door on a deployment whose signer does not list `invited:`, and a
  roster on the container host.
- Each audit frame of a table call carries `signer` beside `subject`, so a value can be traced to the host
  that signed it.
- `tables-migrate --install` takes one key target per signer (`--key SIGNER=TARGET`, where a target is a
  Databricks secret or a file readable by its owner only). It generates one key per signer, writes each only
  to its target and to UMF's key table, and prints only each signer's key id and fingerprint, as SD-035
  3.2 does for one key. Key changes take the signer: `--add-key SIGNER=TARGET` and `--remove-key KEY_ID`.
  Adding or removing a login or a signer is `tables-migrate --signer`. It writes installation state under
  UMF's exclusive lifecycle lock, adds no history entry and moves no head, so both hosts keep serving
  (section 5). Key changes take the same lock in `0.2`. UMF returns each change as data, and the command
  writes it to `audit_events` (4.2).
- `tables-migrate --inspect` runs UMF's inspection and prints what it returns, the signers and their
  digest included. With `--expect-signers DIGEST` it passes the operator's recorded digest, and UMF refuses
  on a mismatch (`identity-signers-changed`). The operator runbook records the digest after each signer or
  key change and passes it at every inspection.
- Each host reads its key as it reads every other secret (`BATTEN_IDENTITY_KEY`, SD-038).
- Batten keeps one code path over a list of signers. A `0.1` installation is read as one signer with its
  logins, every kind, every prefix batten mints and every role, and serves one host as before. Two hosts
  need a `0.2` installation, which is a new installation (section 5); an existing one is not converted.

**Database logins.** Each host has its own database login, and each host's logins belong to its signer:
UMF's `0.2` profile accepts several logins per installation as the logins of its signers (section 5), with
no separate list of host logins. Each host's key verifies only on its own signer's logins, and only for its
own signer's prefixes and kinds. The two hosts are therefore not equally trusted: the staff host may sign
any `workspace-user:` person and the batch identity, the container host only `invited:` people (4.1).

**The database login of the staff host** is the App's own role, with no stored password. The operator
makes it with `databricks_create_role` for the App's service principal and attaches no database resource
to the App; the App mints its own credential, and jobs that run as the App's principal sign in as the same
role. The role must have no `REPLICATION`, which UMF refuses. This was observed on the dev workspace from
2026-12-23 to 2026-12-25 (the shared-login route trials): a role made this way had no `REPLICATION` and no
memberships, and the App and a job running as its principal signed in to it with a minted credential and
`verify-full`. On 2026-12-23 a database resource that made the role itself gave it `REPLICATION`; on
2026-12-25 a resource attached to an already made role left `REPLICATION` off, but a deployment with the
resource attached was not tried, so none is attached and the start check of 3.3 refuses the start if
`REPLICATION` appears. Replacing the App replaces its principal, which is a signer change
(`tables-migrate --signer`), not a new installation.

**The database login of the container host** is its service principal's own Lakebase role. The operator
makes it with the `databricks_create_role` SQL function, which gives it no `REPLICATION` and lets the
installation's owner administer it. It signs in only with the credential it mints (SD-038), and there is no
password login. The role API, and an App's database resource that makes the role itself, both give
`REPLICATION`, which cannot be removed, so neither is used to make it. UMF's login checks (no superuser, row-security bypass, role creation or
replication, and no path to a key reader) are made on that role at installation, at a signer change and
at inspection, and batten makes the same checks at each start (above). This was
seen on the dev workspace: a role made this way had no `REPLICATION` and no memberships, a minted credential
signed in to it over TLS with `verify-full` and a CA bundle the host trusts, and UMF's check held inside the
session and afterwards. A principal outside Apps, restarts and longer periods are confirmed by SD-038's
workspace run.

### 3.4 The outside signer signs people only

A batch value reads every row, so a host that may sign one can read everything, whatever its people may
do. The `outside` signer therefore has the `person` kind only. This is part of the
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
a shared link. Every invitation is redeemed on the container host. The staff deployment's invited door is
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
`INSERT` on `people_seen`, limited by an insert policy to `invited:` subjects (the first-admission write
uses the row count instead of `RETURNING`, so it needs no `SELECT`); `SELECT` and `INSERT` on the removals table (3.6). It has nothing on `identity_pins`, and it
cannot change any other column. Outside people may revoke invitations and remove outside people, as the
application's operations allow; staff do the same from the App.

**Batch work caused by outside input.** One rule, the same in SD-038:

- The `outside` signer never signs the batch identity.
- The container host starts `joined` and no other job. Its service principal holds a run right on the
  `joined` job and on nothing else; with invitations off it holds none. Shape-1 work (3.10) is started by a
  schedule or by a staff action, never by the container host. Any further job the container host would
  start comes back to the owner as a question, with its parameters listed.
- **The job's function is pinned in the job definition.** Today each job's task passes `--function
  {{job.parameters.function}}` and `--inputs {{job.parameters.inputs}}`, and only their defaults are set per
  job (`hosting/databricks/_job.py`, `jobs/databricks.py`). Whoever may run a job may override both in
  `run_now`, so a run right on `joined` would be a run right on every job function with any inputs, as the
  batch identity. The job's task therefore carries its function as a literal, not a parameter. The job entry
  refuses any `function` other than its own. `joined` accepts exactly one input, the admission id, and
  refuses any other. The run's starter is read from the run's creator, never from a parameter. This applies
  to every job of a release, on every host.
- The outside door triggers `joined` for an admission it has just written, as its own service principal,
  with the admission's id. The job runs on Databricks as the release's job identity and signs with the
  `staff` signer's batch key, which the container host cannot read (3.9).
- `joined` reads the admission by id, and the role, the resource scope and the field names from the
  invitation it names. It refuses an admission whose person id is not an `invited:` id, whose invitation is
  missing or revoked, whose role is not one of the `outside` signer's roles, or whose role and scope kind
  the release does not mark as invitable by an outside role when the invitation was written by the outside
  login. It knows which login wrote the invitation from the row's `login` column, which the database fills
  from `session_user` and no runtime role may set. Field values are the joiner's own input, and the
  application treats them as such. What `joined` writes beyond the admission (access rows, the
  application's own records) is the application's operation; it may check the inviter's standing there, as
  the batch identity. `joined` is idempotent per admission.

What outside input can still start: `joined`, with an admission id, for an outside identity in the role
and scope of an invitation it names. It may write that invitation itself, in any outside-invitable role on
any scope of an outside-invitable kind, or reuse any staff-written invitation it can read, past that
invitation's email check and use limit. That is inherent in holding the `outside` key: a compromised
container host can place any outside person in any outside scope, and in any scope staff have invited
anyone to. It reaches no staff role and no staff-only scope kind. This is listed in 4.1.

### 3.6 Removal acts on both hosts at the next call

This section is the removal rule for SD-038, SD-039 and this record.

The identity store gains an append-only table, the removals table `identity_removals (scope, seq, at)`, with `seq` generated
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

**The price** is one more read per admitted call, on the host that holds invited admissions: the container
host. There it is folded into SD-039's per-request session read, one statement over Lakebase's public path,
so it adds no round trip. The Databricks host holds no invited admissions in a two-signer installation, so
it does not read the removals table; it reads only the model digest of 3.8, one primary-key read inside
Apps.

### 3.7 Realtime across hosts

The relay already crosses hosts: both write and poll `realtime_events` under one scope, and each host's
broker delivers to its own subscribers after its own access check. The delivery itself is a scripted check.
Five changes go with it:

- **Channels follow the subset.** A host serves only the channels its subset lists. `"everyone"` in an
  audience means everyone this host admits. A staff channel that is not in the `outside` subset never
  reaches an outside person, whatever its audience. Audiences do not gain roles. A channel that crosses
  hosts is in both subsets, and its audience lists permanent ids of either signer, for example a presenter
  on the App and the people following on the container host. Each host checks the same list for its own
  subscribers.
- **The outside role reads and writes only its own channels.** `realtime_events` has a row policy for the
  outside role: it may select and insert only rows whose channel is in the `outside` subset. `stores-migrate`
  writes that list when it runs with the container host's deployment. Once row security is on, every
  non-owner role needs a policy or it sees no rows, so the same migration gives the staff runtime role a
  permissive policy over every row: it reads, inserts and purges every channel. Staff
  content on staff-only channels therefore never reaches the outside login, and an event it inserts on a
  staff-only channel is refused by the database.
- **The database sets who wrote an event and when.** `realtime_events` gains `login`, with a default of
  `session_user`, and `at` takes a default of the database's `clock_timestamp()`. Neither runtime role may
  insert either column.
- **The 30 seconds is a bound.** Only the staff host purges (the outside role has no `DELETE`), and it purges
  on every poll as well as on every send. An event older than the retention is gone within one poll interval
  while the staff host runs, and a writer cannot keep a row alive by giving it a later time.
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

Both hosts already check at start (section 2): `signing.observe_head` uses UMF's head observation,
which compares six values, the generation and the head, plan, bundle, source and configuration digests.
With two hosts, one may still be running the old release after the operator migrates for the new one. The
read of 3.6 therefore also reads the installed table model's source digest, in the same statement; per
call the host compares that digest only. A key or signer change moves none of the six (section 5), so it
stops neither host. A host whose release has a different digest answers every
call with the uniform `503` (`unavailable`) and fails readiness until it is deployed again with the new
release. The upgrade order is: migrate, then deploy both hosts. Additive store migrations do not stop a
running host, as today.

**The price.** This changes today's single-host behaviour too. Every table-model migration becomes an
outage on each host, from the migration's commit until that host's new deployment takes traffic. On Apps
a deployment took about 30 seconds in SD-035's run. On the container host it is SD-038's rollout time. The
operator deploys both hosts straight after migrating, so expect under a minute to a few minutes. Today the
old host instead keeps serving against a model it was not built for.

### 3.9 Grants, secrets and principals per host

**Stores grants for the outside login.** `stores-migrate` takes the container host's role as
`--person-only-login`, run with the container host's deployment. The operator has made that role with
`databricks_create_role`; `stores-migrate` makes no login and no password. It makes the role a member of a
second runtime role, granted only the components that deployment lists, with these grants:

| Component | Outside role's grants | Why |
| --- | --- | --- |
| `audit` | `INSERT` on `audit_events` except `login` | It appends its own frames and reads none. `audit_events` gains `login`, filled from `session_user`, so every row says which login wrote it |
| `identity` | As in 3.5 | One admitting door; no pins; only the revoke and remove columns may change |
| `permissions` | `SELECT` on `permission_events` and `permission_heads` | It verifies the grants it relies on and writes none |
| `realtime` | `SELECT`, `INSERT` on `realtime_events` except `login` and `at`, for its own channels only (3.7); `SELECT`, `INSERT`, `UPDATE` on `realtime_heads` and `realtime_windows` | It publishes and polls; only the staff host purges |
| `settings`, `transfers`, `notify` | The first role's grants, only if listed | The first release lists none of them for the outside subset |
| `messaging`, `vector`, `model`, `services`, `platform` | Refused at load for a person-only deployment | Any of them would let it read or forge staff-side data |
| agent schema, graph store | Never granted | Staff conversations and graphs are never reachable from it |

Stores grants gain columns (`Grant` with a column list) for `audit_events`, `realtime_events`,
`invitations` and `invitation_admissions`, and stores components gain row policies (`people_seen`,
`realtime_events`): the limits of 3.5 and 3.7 for the second role, and in the same migration a permissive
policy over every row for the first, without which the staff host would see no rows once row security is
on. `invitations` and `audit_events` gain a `login` column filled from
`session_user`, as `realtime_events` does. Both roles get the same column grants, so nobody can set
`login`.

Two more pieces of the identity component are SD-039's, and their grants are set here:

- **The verified email of each admission.** `invitation_admissions` gains `email`, the verified email of the
  person who joined. The outside role inserts it with the admission and may not update it; no role may
  update it. Both roles may read it. `invitation_admissions` also gains `login`, filled from `session_user`,
  and its `joined_at` is filled with the database's `clock_timestamp()` and may not be inserted, so that
  every admission row says which login wrote it and when. It is part of item 3 of 4.1. The automatic merge
  on a verified email (SD-039 3.10, the owner's decision of 2026-12-25) never reads this column or the
  address in a link; it reads only a person's current address in `identity_addresses`, below.
- **Person links.** `identity_links (application, issuer, subject, email, person_id, linked_at,
  linked_by, login)` binds a sign-in pair to a permanent id, one row per pair (the pair is the key). The
  outside role may select from it, to find a person by a bound pair, and insert into it, for the merge at a
  first sign-in (SD-039 3.10), which writes one row in one transaction under the join lock. Its insert
  policy admits only a `person_id` with the `invited:` prefix; `login` is filled from `session_user` as in
  `audit_events`, and `linked_at` with the database's `clock_timestamp()`, neither insertable. It may not
  update or delete. The operator's `person-link` command, in the operator profile, inserts rows and rebinds
  pairs (updates `person_id`) at a link. Nobody deletes a link. The staff role has no grant on it. While it
  is taken over, inserting a link gives a container host nothing it did not already have: it can already
  bind a pair it chooses to any `invited:` id through an admission row, which is found by its pair (items 1
  and 2 of 4.1). What it adds is what outlasts the compromise: a link cannot be ended, only rebound (item 11
  of 4.1).
- **Current addresses.** `identity_addresses (application, person_id, address, fold_key, login, set_at)`
  holds each person's current address, which is the only thing the merge looks up (SD-039 3.10). It is
  append-only: the newest row for an application and person is the current address, and a newest row whose
  `address` is null means the person has none and is found by nobody. `address` is kept exactly as given;
  `fold_key` is computed by batten's own fold function (SD-039 3.6), never by PostgreSQL's `lower()`.
  `login` defaults to `session_user` and `set_at` to the database's `clock_timestamp()`, and neither is in
  any role's insert column grant. It holds many rows per person, so its key is a sequence the database
  generates, not (application, person_id), and "newest" means the highest sequence value, not the latest
  `set_at`, so that two rows written in one transaction are still ordered. An index on (application,
  person_id, sequence) finds the newest row, and a
  non-unique index on (application, fold_key) serves the lookup, so that two holders are both seen and the
  merge is refused `merge_ambiguous`. The outside role may select from it and insert only `application`,
  `person_id`, `address` and `fold_key`; its insert policy admits only a `person_id` with the `invited:`
  prefix that has no `identity_ended` row. It may not update or delete. A refused insert aborts the
  transaction it is in, so the door does not attempt one for a person with the ended mark (one linked back
  after `person-end`) and the sign-in goes on. When the door writes a row, and with which address, is
  SD-039 3.10's; the recovery step of 4.1 relies on its writing a person's address again after a clear.
- **The ended mark.** `identity_ended (application, person_id, ended_at, login)`, keyed by (application,
  person_id) so that it is set once; `ended_at` and `login` are filled by the database. The outside role may
  only select from it.
- **The operator's writes.** The operator may insert into both tables: `person-end` inserts a row with no
  address and the ended mark, and `person-link` inserts a row with no address for the newer id. Nobody
  updates or deletes a row of either table. The staff role has no grant on either, and the staff host never
  reads them.
- **One binding per pair.** A pair is bound once, to one person (SD-039 3.10), and the database keeps that
  true for the outside role: a trigger refuses its insert of a link whose pair has a live admission (no
  `removed_at`) under a different `person_id`, and its insert of an admission whose pair has a link to a
  different `person_id`. Rows written before that rule, or by the operator, can still disagree, so the door
  has one rule as well: when a pair's link and its live admissions name different ids, the sign-in is
  refused (`pair_conflict`), with the audit naming the link row and each admission row, and nothing is
  merged, moved or written. The operator resolves it with `person-link`. SD-039 at `ea281e2a` states no
  other rule. The owner may choose another at review.

**Secrets each host holds.** SD-038 3.6 points to this table.

| Secret | Databricks host | Container host |
| --- | --- | --- |
| Identity key | the `staff` signer's | the `outside` signer's |
| Database login | no password: the App's own role, made with `databricks_create_role`, with the credential the App mints (3.3) | no password: its service principal's role, made with `databricks_create_role`, with the credential it mints (3.3) |
| `BATTEN_HOST_MATERIAL` (cursor and saved-result secrets) | its own | its own, different value; cursors and saved results are used on the host that issued them |
| Ledger key (`BATTEN_LEDGER_KEY`) | yes: it writes the ledger | yes, read only: it verifies realtime channel and capability grants (CONTRACT-027). It can compute an event but cannot write one |
| Service principal credential | the App's own principal (platform) | its own principal's secret. It is also its database login: the host mints its database credential with it |
| Sign-in client secret | none | SD-039's |
| Notification credentials | its own, if listed | none in the first release |
| The release's job identity and its batch key | in the job's secret scope | none |

**The container host's service principal** is its own principal, not the App's or the jobs'. It holds:
`CAN_USE` on the Lakebase project and a role on the release's database only, with no `CAN_MANAGE` (that
would make it `databricks_superuser` and a key reader); a run right on the `joined` job only, whose function is pinned (3.5); and no
read on any secret scope, so it cannot reach the staff key, the ledger key's staff copy, the staff host
material or the job's batch key. It is granted volumes only if its subset uses files, and the model endpoint
only if its subset uses a model. The first release grants neither. The workspace run checks each grant.

### 3.10 A hook on the container host that must read more than its caller may

Some operations of an outside subset need a result that the caller's own rows cannot give: an aggregate
over many people's answers, or a lookup through an index that people may not read. On the Databricks host
such hooks use the batch identity. The `outside` signer may not sign it (3.4), and that rule stays: with
it, a separate key protects nothing. Three shapes were weighed.

1. **Computed on the staff side into rows the outside roles may read.** A job of the staff deployment, or
   a staff operation, computes the aggregate or the index entries as the batch identity. It writes them into
   result tables whose rules let the outside roles read them, usually through access rows that only that job
   and `joined` write. The work is started by a schedule or by a staff action, never by the container host
   (3.5). Batten adds nothing: scheduled jobs (CONTRACT-020), `batch_tables` and the rule of 3.5 exist or are
   designed here. The cost is the application's, and the result is up to one schedule interval late.
   **What a compromised container host gains:** nothing beyond the result rows, which outside people may read
   anyway.
2. **A narrow service identity that the outside signer may sign.** The release would declare a service.
   The model's rules would name it table by table, as an audience distinct from people and from batch, and
   the `outside` signer would list the services it may sign. UMF would add a third value kind, `service`, a
   `services` member per signer, a `service(<name>)` audience in row rules, and their conformance. Batten
   would add service declarations, `context.service_tables(name)` limited to the hooks that declare it, and
   audit of each use. That is about 3 to 4 UMF days and 2 to 3 batten days. **What a compromised container
   host gains:** everything the service may read, in every scope. When every table the service reads is one
   that outside people may read row by row, that is no more than the outside key already gives. The key can
   sign as every `invited:` id, and the outside login can read every admission. It is wider only when the
   service reads rows that no outside person may read.
3. **Computed in the database.** The model would declare an aggregate read that runs with the owner's rights
   and returns only the aggregate: a function the person role may call, with its thresholds in the model. A
   compromised host would then gain only what the function returns. This needs a new UMF construct, declared
   aggregate reads, about 4 to 6 UMF days.

**Decided: shape 1.** Shape 2 is not offered. The reason is not that it is always wider than the outside
key; as said above, it often is not. The reasons are:

- shape 1 adds nothing to batten or UMF, and keeps one code path;
- a third value kind would be fixed in the signed contract for good;
- shape 2 costs about 5 to 7 days for cases that shape 1 serves now and shape 3 would serve better later.

Shape 3 goes to UMF as a request.

**The first application, mapped.** Its planners have listed every operation of its outside subset that
used the batch identity on the Databricks host, and confirm shape 1 for each:

- **Four aggregate results** are recomputed by one staff-side job, every 5 minutes or on a staff action.
  It recomputes only the scopes that have changed. It writes each result with its time and count, and writes
  the access rows that gate who may read it. Pages show the time of the result. The cost is up to 5 minutes
  of lateness, and one wait of up to 5 minutes for a person whose access depends on finishing something.
- **Two writes become requests.** Two writes that needed the batch identity become a person's write of a
  request row, which the same job acts on, or move to the staff subset.
- **The other reads need no batch identity.** Every other read, the account lookup included, is a person's
  read under the model's rules.
- **`joined` is the only batch step the container host causes.** It writes the application's access rows
  for the invitation's role and scope.
- **Nothing reopens the service identity.**

It asks batten for a scheduled job every 5 minutes, which CONTRACT-020 already covers, and for `joined`
as 3.5 defines it.

## 4. What it does not cover

### 4.1 What a fully compromised container host can still do

Assume an attacker runs code in the container host's process and holds everything it holds (3.9). It never
holds a staff person's token, the `staff` key, the `staff` login, the batch key or a secret scope. The two
hosts are not equally trusted: the `outside` key verifies only on the container host's login and only for
`invited:` people (3.3). After the
design above, each item is marked **reading**, **forging** or **denying service**.

| # | What it can do | Kind |
| --- | --- | --- |
| 1 | Read and change the data of every outside person of every client: it can sign as any outside person, in every resource scope those people's rows reach, and act in its own process with any in-app role. Roles in its own process reach no row beyond what its outside subjects' rows reach. The database stops it at staff subjects and the batch identity. The signer's bound on roles is not counted: no row rule reads roles today | reading and forging (within outside people) |
| 2 | Place any outside identity in a role and scope, and run `joined` for it (3.5). It can write the invitation itself (any outside-invitable role, any scope of an outside-invitable kind), or reuse any staff-written invitation it can read, past that invitation's email check and use limit. It reaches every scope staff have invited anyone to, of any kind, but no staff role and no staff-only scope kind | forging (within outside roles) |
| 3 | Read every invitation (inviter, invitee address, role and scope; not the secret, which is hashed) and every admission (issuer subjects, roles, scopes and the joiner's field values) | reading |
| 3a | Revoke any invitation, staff-written ones included, and remove any outside person | denying service |
| 3b | Insert removal rows so that the container host drops its held admissions on every call | denying service |
| 4 | Append audit rows and first-admission rows marked as its own: the database fills `login` on audit rows, and first admissions may name only `invited:` subjects | forging (its own rows only) |
| 5 | Read the permission ledger: every request and decision. It holds the ledger key to verify grants, so the database grant (`SELECT` only) is the only thing between it and a forged approval | reading |
| 6 | Insert realtime events, to anybody on them, on the channels both subsets serve, which staff screens receive | forging (shared channels only) |
| 7 | Fill realtime send windows or move a head, so that realtime sends are refused (`backpressure`) | denying service |
| 8 | See who is connected, and as which subject (`application_name` in `pg_stat_activity`), without the query text. It also sees every login name, the staff host's included, in `pg_stat_activity`, `pg_roles` and `pg_auth_members`; a login name gives nothing without its credential | reading |
| 9 | Use the shared database's compute and connections until staff calls slow down or fail | denying service |
| 10 | Start `joined` as often as it likes, with admission ids only; the job is idempotent but costs compute | denying service |
| 11 | Leave forgeries that outlast the compromise. A link it writes keeps sending its pair to the chosen `invited:` id on a rebuilt host, because a link cannot be ended, only rebound by the operator. And through the automatic merge (SD-039 3.10), it can insert a current address in `identity_addresses` for any live, unended `invited:` person, and so claim that person for a later merge: whoever next signs in under a new pair with that address verified is merged into them, the attacker with an address it controls or a later invitee drawn into an id the attacker holds. If another person already holds the address, the merge is refused (`merge_ambiguous`) instead. It is a known limit of the accepted design, bounded as item 2 is: only `invited:` ids with no ended mark, only rows the outside role may insert, never a staff id; the operator's recovery below finds and clears the rows | forging (persists after the compromise) |
| 12 | Write one address as current for many `invited:` people, so that every later merge for that address is refused (`merge_ambiguous`) until the operator settles it. The recovery below clears it | denying service |

**Closed by the design, and how.**

- **Staff impersonation through forged admissions:** one admitting door (3.5).
- **Overlapping prefixes:** UMF's checks at installation, at a signer change and at inspection (section 5).
- **Signing with the `outside` key from another login:** `wrong-signer-login` (section 5).
- **Running any job function with any inputs through a run right on `joined`:** the function is pinned in
  the job definition, and `joined` accepts only an admission id (3.5).
- **Other batch work, and `joined` with a staff role or staff-only scope:** 3.5.
- **Changing an invitation's role, scope or inviter:** column grants, so only `revoked_at` and `removed_at`
  change.
- **Pins:** no grant.
- **Hiding a removal:** append-only removal rows.
- **Reading the audit:** `INSERT` only.
- **Forging audit rows as another login:** the database-filled `login`.
- **First admissions for staff subjects:** the insert policy.
- **Writing the ledger's events and heads:** `SELECT` only.
- **Reading staff-only realtime channels, writing to them, deleting events, keeping events past 30
  seconds:** the channel policy, no `DELETE`, the database's time, and purge on poll (3.7).
- **Messaging, vector, model, services and platform:** refused for a person-only deployment.
- **Rebinding or deleting a person link:** the outside role may only insert a link for an `invited:` id, marked with its login and the database's time (3.9); only the operator's command rebinds, and nobody deletes.
- **Binding one pair to two ids:** the trigger and the door rule of 3.9.
- **A merge between the rebuild and the recovery:** recovery comes before traffic (below).
- **Agent and graph stores:** never granted.
- **Host material:** one per host.
- **Secret scopes, other jobs, `CAN_MANAGE`, volumes and the model:** 3.9.
- **Staff tokens:** they are held in the App's process only (`TokenVault`) and never written to a store.
- **Outside people's sessions:** they are SD-039's, and add nothing beyond item 1.

**What a leak of the container host's service principal secret gives**, without the host's process: it can
mint the database credential, so items 2 to 9, 11 and 12 of this table, and run `joined`, item 10. Item 1 also
needs the `outside` identity key. SD-038's owner question cites these rows.

**Recovery after a compromise of the container host,** once the host is rebuilt with a new key, login
credential and host material. The window runs from the earliest time the compromise could have begun to the
rebuild. The operator lists every `identity_links` row whose `login` is the container host's login and whose
`linked_at` falls in the window, and every `invitation_admissions` row with that login and a `joined_at` in
the window; both columns are filled by the database, so the host could not have set them. Each link is
checked against the `identity:merged` audit rows and the issuer's own records. A link that cannot be
confirmed is rebound with `person-link` to the id its pair's own confirmed admissions name, and a pair with
none is rebound to a new id the operator ends with `person-end`, so it signs in as nobody with any access. An
admission that cannot be confirmed is ended with `removed_at`. The operator also clears, by inserting a row
with no address, every current address in `identity_addresses` whose newest row the container host's login
wrote inside the window. Those people miss one automatic merge until the door writes their address again
(SD-039 3.10). **Recovery comes before traffic:** the rebuilt host is given no sign-in until the clearing has
run. Otherwise the attacker could sign in under a new pair between the rebuild and the clearing and merge
into a person whose address it rewrote, and that link, written by the rebuilt host's login after the window,
is one the listing above would not find. The runbook step says so. Addresses left in link and admission rows need nothing, because the merge
never reads them. No further mechanism is added for a taken-over container host: what it can still do is
this table's, with this recovery.

Settings, transfers and notifications are not listed for the outside subset in the first release. If a
later subset lists one, its rows come back into this table first.

Items 3, 5 and 8 could be removed by row rules on the stores by host: invitations, admissions and the ledger
limited to each host's own rows, and the database's statistics hidden. That is about 3 to 4 days (section
10). Items 1, 2, 6, 7, 9, 10, 11 and 12 stay with any split:

- items 1 and 2 are the container host's job, and item 11 follows from item 2 and the automatic merge;
- item 6 is what a channel shared by both hosts is for;
- items 7, 9 and 10 need limits per login on the database, and item 12 follows from the merge as item 11 does.

### 4.2 Other limits

- **Platform administrators can read every key.** On Lakebase, members of `databricks_superuser` can read
  both keys and sign as anybody (SD-035 5.1). Nothing here changes that.
- **The installation's owner can change the signers.** Whoever acts as the owner role can add a login to
  a signer or widen its prefixes, with no history entry and no head change (section 5). It needs no command:
  a direct `UPDATE` of the signer rows leaves no command audit record, and an added login that passes the
  login rule, such as a SET-only role the attacker controls, passes inspection's other checks. What
  detects it is the signer digest, which covers every signer's logins, kinds, prefixes, roles and key ids,
  and changes when any key is added, removed or replaced (section 5). It detects changes only: it does not
  detect whoever acts as the owner role reading an existing key and using it. If UMF's contract cannot make
  the digest change for a key replaced in place under the same id, this item must name such a replacement as
  not detected. The operator runbook records it after each signer or key change and passes it to every
  inspection (`--expect-signers`, 3.3). A login or key added under the owner role is then refused at the next
  inspection that carries the expected digest, checked by the machine, not by eye. Until that inspection
  runs, the added login or key works. The `tables-migrate --signer` command also writes an audit row to
  `audit_events` from the change UMF returns. The staff runtime role and the operator can read it and the
  outside role cannot (it has `INSERT` only). The store's owner can delete that row, and is the same actor
  as the installation's owner. Keys were the same before `0.2`; the digest now covers them too.
- **Realtime messages are hints.** Item 6 means an application should treat a realtime message as a reason
  to read again, never as data to trust.

## 5. What UMF changes: `umf.signed-identity/0.2`

This section states what UMF must guarantee and what must be proved, so that it can be lifted into UMF's
CONTRACT-087 as it stands. How UMF builds it is UMF's. Everything not said here is unchanged from `0.1`.
Where it refers to batten, it says "batten SD-040".

**Signers are installation state, not configuration.** They are kept as the key table is: owner-only rows,
not part of the retained configuration, not in any digest, and not in the migration history.

- The configuration names only `identityProfile: umf.signed-identity/0.2`. `identityHostLogin` and
  `identityBatchLogin` are not members of a `0.2` configuration.
- Installation creates the first signers, from the operator's input, in the same transaction as the first
  keys.
- A later signer change takes the exclusive lifecycle lock, and key changes take the same lock, new in
  `0.2`. Examples are adding
  a login to a signer, removing one, and adding or removing a signer with its keys. It adds no history
  entry, and changes no head, plan, bundle, source or configuration digest. A host that compares UMF's head
  observation (generation and five digests) keeps serving through it. This is the requirement:
  **hosts keep serving through a signer change.**
- Inspection checks the rows for grammar, overlap and the login rule, and checks the table's protection.
  It compares them with nothing, because there is no retained copy, just as for keys.
- **Inspection returns the signers and their digest.** It returns data or a refusal, and prints nothing;
  the host's operator command prints it. The data is every signer's name, logins, kinds, subject prefixes,
  roles and key ids, never key material. The digest comes from a pure core function behind the one
  dispatch: canonical JSON with signers ordered by name, and each list in byte order, then SHA-256. The
  digest must change when any key is added, removed or replaced, a key replaced in place under the same id
  included. Key material never leaves the database and appears in no output; how the digest covers a
  replaced key (for example a fingerprint of each key computed inside the database, folded into the digest
  and never returned on its own) is for CONTRACT-087's text to fix.
  Inspection accepts an optional expected signer digest and refuses on a mismatch
  (`identity-signers-changed`), as it already does for expected heads. This is the only way to catch a
  direct write by the owner role that passes every other check.
- **A signer or key change is returned as data.** UMF holds no audit store. It returns the change: the
  signer rows before and after, with their digests. The host records it.
- **The cost of this form:** a signer change leaves no trace in the migration history. Nothing recomputes
  the signers from the bundle. An installation's signers are known only from the installation, and from
  the digest its operator recorded.

**A signer.**

| Member | Rule |
| --- | --- |
| `name` | `[a-z0-9_-]{1,32}`, unique in the installation |
| `logins` | 1 or 2 exact login names. No login belongs to two signers |
| `kinds` | A non-empty subset of `person` and `batch` |
| `subjectPrefixes` | 1 to 16 non-empty strings of at most 64 UTF-8 bytes; empty when `kinds` is `[batch]` |
| `roles` | Role names, each 1 to 63 UTF-8 bytes with no control characters, strictly ascending by bytes; or `["*"]` alone for every role, where `*` may not appear with other names; `[]` when `kinds` is `[batch]` |

There are 1 to 8 signers. At most one signer may sign `batch`; a batch-only signer counts toward that limit,
so a separate batch login is a signer of its own with `kinds: ["batch"]`. Roles are checked against the
grammar, not against `applicationRoles`, so that adding an in-app role needs no configuration change.
The verifier compares roles byte for byte. CONTRACT-087 gains the same byte limit for roles in the value,
which the database does not check today.

**Prefixes are bytes.** "Starts with" and "is a prefix of" compare UTF-8 bytes, under C collation or on
`convert_to(…, 'UTF8')`, whatever the database's collation. Installation, every signer change and
inspection refuse with `identity-signer-overlap` when a subject prefix of one signer is a prefix of a
subject prefix of another signer, equal strings included. That is exactly the condition that no subject
can belong to two signers.

**No groups in `0.2`.** A `person` value that carries any group is refused for every signer
(`wrong-signer-group`). Group rules are not built (`memberOf` is refused under the profile), and batten
signs no groups. Group bounds per signer change the signer table, a change in the bundle's identity
steps, so they come with the next profile. Carrying them now would add a member with no effect. The host's
session refuses to sign a `0.2` value with groups, before signing. `0.1` installations keep accepting groups
as today.

**The login rule, per signer.** Every login of every signer passes today's login checks: it can log in,
and neither it nor any role it reaches has superuser, row-security bypass, role creation or replication.
It reaches no key reader, and no role it reaches may read or change the key or signer tables. In addition:

- a login holds `personRole` exactly when its signer has `person`;
- it holds `batchRole` exactly when its signer has `batch`;
- each with SET only, without INHERIT or ADMIN, and nothing else.

Otherwise installation, a signer change and inspection refuse with `identity-login-invalid`, as today.
UMF makes these checks at installation, at a signer change and at inspection. It does not make them when a
host starts.

**The login rule exists once.** It is a pure operation over catalog facts: the login's attributes, its
memberships with their SET, INHERIT and ADMIN options, the attributes of every role it reaches, and the
privilege answers on the key and signer tables for the login and for each role it reaches, with the kinds
expected. It returns pass or one of four answers, one per rule: `cannot-log-in`, `privileged`,
`reaches-identity-tables` and `wrong-roles`. Batten SD-040 3.3 maps them one to one to its refusals. UMF's installation, signer change and inspection call it on the facts they read. A host's start
check reads the same facts and calls the same operation (batten SD-040 3.3), so no host holds a copy.

**Keys.** Each key belongs to exactly one signer. One or two keys are active per signer. Key commands take
the signer. Removing a signer's key refuses every value it signed. The key and signer tables have the
same protection: the owner role owns them, every other grant is revoked, and nobody else may read or change
them. Installation and inspection prove that, with `identity-key-exposed` and `identity-signers-exposed`.

**The value and its signature do not change.** A `0.2` value is signed over the same bytes as a `0.1`
value: the HMAC input still begins with the literal `umf.signed-identity/0.1`. That string names the value's
format, not the installation's profile, and the two must be kept apart. `fixtures/signed-identity/vectors-0.1.json`
stays valid for `0.2`.

**Verification.** Today's steps 1 to 6 are unchanged. Step 7 becomes: find the signer of the key that
verified, in the same call that reads the key, then require:

- the session user is one of that signer's logins (`wrong-signer-login`, which replaces `wrong-login`);
- the value's kind is in its `kinds` (`wrong-signer-kind`);
- for a `person` value: the subject starts with one of its `subjectPrefixes`, by bytes
  (`wrong-signer-subject`), every role is in its `roles` (`wrong-signer-role`), and it carries no group
  (`wrong-signer-group`);
- a `batch` value is checked against `kinds` only. Its roles and groups are already empty by the value's
  rules, and its subject is the batch subject, which no prefix governs.

The causes are checked in that order, after `wrong-kind`. Rule functions keep their behaviour: any refusal
is no access. The number of verifications still does not grow with the number of rows.

**The signer's name.** A new function, `umf_identity_signer()`, executable by `personRole` and `batchRole`,
verifies the current value as the session function does, raises `28000` on refusal, and returns the
verifying signer's name. `umf_identity_session(expected)` keeps its result shape. No function lists signers
or logins to a runtime role. Tools that need the map read the table as the operator.

**A `0.2` installation is a new installation.** An installation cannot change its identity profile, as
CONTRACT-087 already says and as the owner decided on 2026-12-21 (install again, do not convert). There is no
migration from `0.1` to `0.2`. Issue 335 (two logins, so a password can rotate without an outage) is met for
every `0.2` installation. It is not the only answer to that issue: a host that signs in as a role made with
`databricks_create_role`, with a credential it mints, has no password to rotate (batten SD-038 section 12).

**`0.1` keeps working, proved byte for byte.** A `0.1` configuration compiled by the new UMF must give the
same statements as the `0.10.24` bundle, byte for byte, or inspection of an existing `0.1` installation
reports `identity-catalog-mismatch`. This is proved by a case, not assumed.

**One copy of the identity SQL.** The `0.2` statements, the signer grammar, the overlap check and the
statements of a signer change exist once, in UMF's Rust core, behind the one dispatch (UMF ADR-010).
Inspection compares the installed functions with the bundle's own verified steps instead of regenerating
them in a second copy.

**What must be proved.** UMF names the fixture files with ADR-011 `Fixtures:` lines in CONTRACT-087.

- Operation cases: each signer refusal, equal and nested prefixes, byte semantics, the role grammar and
  `["*"]` alone, the batch rule, a login in two signers, the `0.1` byte identity, the signer digest (the
  same rows in any order give the same digest, and changing any one member changes it), and each answer of
  the login rule.
- Database cases on PostgreSQL 18:
  - each `wrong-signer-*` cause through the session (`28000`) and as no rows through direct SQL;
  - one signer's value on another signer's login;
  - a `batch` value from a person-only signer;
  - a removed signer's key;
  - the signer table's protection;
  - the login rule per signer;
  - a signer change with values signed before it, and a host's head observation unchanged across it;
  - inspection reading the signer rows in whatever order they come and returning their digest, and
    refusing with `identity-signers-changed` against a different expected digest.
- The database harness today connects with one login per run, so `session_user` is fixed. The central
  cases need a login per session, and the harness must gain that first.

**It needs a UMF release** (and its `umf-migration-runtime` asset, batten ADR-025 decision 2) before batten
can use it. It rides an ordinary UMF release once the change is reviewed and merged. No release is cut only
to move batten's pin, and the owner tags it, asked at the time. The UMF-side review sizes it at about 8 to 11
agent-days in six slices (U0 to U5): design, the pure core, retiring the second copy, the database corpus
with a login per session, the host layer, and the release notes with the managed-service run. Dropping group
prefixes and the listing function, as above, brings it to about 7 to 10. Returning the signers and their
digest with an expected digest, and taking the lifecycle lock for key changes, fit inside that range. The
login rule as one pure operation adds half a day to a day: about **7.5 to 11** agent-days. The host layer (U4) is written after
UMF's prepared-tables slices rewrite the same head and session entry points. So it rides **0.11.1**, or 0.11.0
if U4 merges before that release; 0.11.0 is not held for it.

## 6. Seams with SD-038 and SD-039

- **SD-038** puts `host.platform` in the prepared deployment, and this record adds `subset` and `signer`
  there. Both host kinds load a deployment with one loader and serve it through one gate and one cut
  registry. The container host reads `BATTEN_IDENTITY_KEY` with its secret reader, has its own host
  material, holds the secrets in 3.9's table, connects with one login for the tables and the stores, and
  never migrates. Its service principal holds only the grants in 3.9, and runs only the jobs in 3.5.
- **SD-039** gives the host `(issuer, subject)`. The host maps it to an actor through SD-034's admissions,
  whose permanent id is `invited:<32 hex>`, the `outside` signer's one prefix. Each registered issuer lists
  the roles its people may hold, and those roles are the signer's roles. SD-039's session read carries 3.6's
  epoch read in the same statement. The container host holds no person token. Its sessions tables are
  granted to the outside login only.
- **Removal** is 3.6 for all three records.
- **Migrations.** Slice 3 here (the removals table) and SD-039's slice 3 both add migrations to the `identity` store component.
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
   outside login is refused (`wrong-signer-login`). A host started with the other host's key refuses to
   start, and so does a host whose login holds `batchRole` while its signer has no `batch`. A login added
   to a signer with `tables-migrate --signer` while both hosts serve stops neither.
3. **A forged admission aimed at the staff door admits nobody.** The outside login writes an
   `invitation_admissions` row with a `workspace-user:` person id, a staff role and a real staff user id.
   The staff host does not admit by it, signs nothing new for it, and that staff person's role is
   unchanged. The outside door refuses the same row. A staff deployment with an invitation allowance in a
   two-signer installation is refused at preparation. `joined` started on that row refuses it. An
   invitation the outside login writes for a staff role, or for a scope kind not marked invitable by an
   outside role, is refused when written and again by `joined`.
4. **A run right on `joined` is a run of `joined` only.** The container host's principal calls `run_now` on
   the `joined` job with `function` overridden to another job function, and with extra inputs: each run is
   refused by the job entry, and the run's starter is the principal, whatever parameter is passed.
5. **Removal on one host acts on the other at the next call.** An outside person removed by a staff
   operation is refused on the container host at their next call, and their open stream ends at the next
   heartbeat.
6. **Realtime crosses hosts** in both directions, on a channel both subsets serve. A message to one person
   reaches only them. The outside login cannot select or insert an event on a staff-only channel. An event
   older than the retention is gone within one poll of the staff host, whatever `at` a writer tried to set.
   `"everyone"` on a staff-only channel reaches no outside person. The staff role reads and purges every
   channel.
7. **Migrations run once.** The operator command migrates, and neither host migrates at start. A host whose
   release differs from the installed model refuses to start. A running one answers `503` after the
   migration until it is deployed again.

Also tested:

- the outside login's grants are exactly those in 3.9;
- a person-only deployment that lists messaging is refused;
- an environment with a `user:` audience on a shared installation is refused;
- a roster on the container host refuses the start;
- audit frames name the signer, and audit rows the login that wrote them;
- the outside login cannot insert a first admission for a `workspace-user:` subject;
- the outside login cannot insert a link for a pair whose live admission names another id, nor an admission
  for a pair linked to another id; a pair whose link and admission disagree is refused `pair_conflict`;
- `login`, `linked_at` and `joined_at` on links and admissions, and `login` and `set_at` on addresses, cannot
  be set by the outside login;
- the outside login cannot insert an address for a `workspace-user:` id or an ended person, cannot update or
  delete an address, and cannot write the ended mark; a second ended mark for one person is refused;
- each start refusal of 3.3's login check, one case each: a login that cannot log in, one that reaches a
  privileged role, one that reaches a key reader or the signer table, one with an extra membership, and one
  holding `personRole` with INHERIT;
- a `0.1` installation serves one host as before, on the UMF release that brings `0.2`; UMF proves its
  statements unchanged byte for byte (section 5).

Until SD-038's host exists, the second host in these tests is a second Databricks host deployment with its
own subset, signer and login. When it exists, the same tests run with one host of each kind.

## 8. What only a workspace can prove

On the dev workspace, with a scratch Lakebase project deleted afterwards:

- that a role made with `databricks_create_role` for the container host's service principal passes UMF's
  login checks, and that the principal signs in with a minted credential;
- that the platform's event triggers leave the signer columns, the column grant and the second runtime
  role as the checks expect;
- that the container host's principal holds exactly 3.9's grants: no secret scope, no `CAN_MANAGE`, a run
  right on `joined` only, and that `run_now` with `function` overridden is refused there too;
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
| 2 | Two-host test harness on one database (two Databricks deployments); relay check; permanent ids, `user:` audience refusal; the writer and time columns, the channel policy, purge on poll (3.7); acceptance 6 | slice 1 | 3.5 to 4 |
| 3 | Removal and version across hosts (3.6, 3.8): `identity_removals`, the per-call read, `503` on a changed model; acceptance 5 and 7 | slice 2 | 2 to 3 |
| U | UMF `0.2` (section 5): UMF's slices U0 to U5, in UMF 0.11.1, or 0.11.0 if its host layer merges first | this record accepted; UMF's prepared-tables host slices; the owner's tag | UMF 7.5 to 11 |
| 4 | Signers in batten (3.3): the UMF `0.11.x` bump, the probe with `umf_identity_signer()`, the start login check, `signer` in audit, per-signer keys and `--signer` in `tables-migrate`; acceptance 2 | U; SD-038 slice 2; lock pull requests 296 and 299 | 3.5 to 4.5 |
| 5 | Person-only signer, one admitting door and the outside role (3.4, 3.5, 3.9): entitlement reads as the person, `joined` from the invitation, column grants, `--person-only-login`, host material per host, the outside-invitable mark, the job function pin, the audit `login` column and the `people_seen` policy; acceptance 3 and 4 | slice 4 | 5.5 to 6.5 |
| 6 | The same tests with SD-038's host as the second host | slice 5, SD-038, SD-039 | 1 |
| 7 | The workspace run (section 8) | slice 6 | 2 |

Batten: 21 to 26 days. The first draft had 15 to 19. The review rounds added:

- the admissions fix with the outside-invitable mark, about 2 days;
- grants per component with column grants and policies, about 2;
- channels in subsets and the realtime bound, about 1.5;
- the job function pin, about 0.5;
- host material per host, about 0.25;
- the start login check and the signer command, about 0.5. With the login rule in UMF, the start check
  reads catalog facts and maps UMF's answer instead of holding the rule's SQL; slice 4 stays 3.5 to 4.5.

UMF: about 7.5 to 11 agent-days, from the UMF-side review's 8 to 11 for six slices (U0 to U5) with no
conversion of `0.1` installations, less group prefixes and the listing function, which this record drops,
plus half a day to a day for the login rule as one pure operation (section 10). Retiring UMF's second copy
of the identity SQL stays in. It rides UMF 0.11.1, or 0.11.0 if its host layer
merges before that release. Batten moves to UMF 0.11.0 for UMF's prepared tables anyway, so slice 4 is then
a patch bump. Slices 1 to 3 need nothing from UMF, SD-038 or SD-039, and can start once this record is
accepted. After SD-038 and SD-039 land,
slices 6 and 7 remain: about 3 days.

**Job definitions.** Pinning each job's function (slice 5) changes the job definitions of every deployed
release, on the Databricks host alone too. The operator regenerates them with the release that ships slice
5. A job left with the old definition, whose function is a parameter, is refused by the new job entry and
does not run.

**Start refusals.** Every new refusal at start in these slices extends the one table of start refusals in
`signing.observe_head` (batten pull request 310), which both hosts use. None adds a second mapping.

**Shared ground.** Slice 4 moves UMF's version, which changes every host lock under `hosting/locks/`,
`scripts/host_locks.py`'s output and the ADR digest tables. It is announced before it starts.

## 10. Decisions for the owner at acceptance

The owner accepted this record on 2026-12-25, as it stands, for the first release, answering the
question below with "Yes, accept as it stands for the first release (recommended)".

**Decided in this record; the owner accepted them.**

- The outside signer signs people only, never the batch identity (3.4). Its roles are limited to outside
  roles; in the database that limit takes effect when UMF's role rules exist (3.3).
- Batch work caused by outside input is limited by the rule in 3.5. The container host starts `joined`
  and no other job, and every job's function is pinned in its definition. `joined` takes role and
  scope from the invitation, and refuses staff roles and every role or scope kind the release does not mark
  as invitable by an outside role.
- One admitting door per installation with more than one signer (3.5).
- The login rule exists once, as a pure UMF operation over catalog facts, used by UMF's inspection and by
  each host's start check; batten maps its answer to its own refusal names and keeps no copy (3.3, section
  5). This follows the principle of no parallel code bases. It adds half a day to a day to UMF.

**The owner's word at release time.** The UMF tag for `0.2`, on an ordinary UMF release (section 5).

**The one question, in short.** If the client host were fully taken over, the attacker could read and
change every client person's data across all clients, add outside people to client resources, read every
invitation, admission and permission decision and see who is online, put false live messages on screens both
hosts share, and disrupt service. It could not act as staff, run any job but `joined`, approve anything, read
the audit or any staff-only data, or reach staff tokens or secrets. Do you accept this for the first release
(recommended), or spend 3 to 4 more days so that it can no longer read invitations, admissions, permission
decisions or who is online?

**In full.** Accept the items left in table 4.1 for the first release? With the grants and
policies of 3.9, a fully compromised container host can still:

- read and change the data of every outside person of every client, which holding the outside key gives
  anyway, acting in its own process with any in-app role, since no database rule reads roles yet;
- place any outside person in any outside-invitable role and scope, and in any scope staff have invited
  anyone to (forging);
- read every invitation and admission, the permission ledger, and who is connected (reading);
- insert realtime messages on channels both hosts serve (forging);
- deny service by revoking invitations, removing outside people, and through realtime windows, removal
  rows, `joined` and the shared database.

It cannot act as a staff person or the batch identity, admit anybody to the staff host, run any job but
`joined`, forge an approval, read the audit, write an audit row as another login, read a staff-only realtime
channel, use its key from any other login, or reach staff tokens, agent sessions or secret scopes. It
can see login names, the staff host's included, which give nothing without the credential.

- **Option 1, accept:** the cost is in the slices above.
- **Option 2, split the stores by host with row rules:** about 3 to 4 more days. It removes the reading of
  invitations, admissions, the ledger and who is connected, and leaves the rest.

Recommendation: accept for the first release, with applications treating realtime messages as hints, and
split the stores if outside hosts multiply.
