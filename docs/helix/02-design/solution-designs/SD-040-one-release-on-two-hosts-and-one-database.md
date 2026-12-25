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
profile (section 5) and a UMF release, which only the owner tags. Batten is read at `24080727`, UMF at
`umf-v0.10.24`.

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

## 3. The design

### 3.1 Two prepared deployments, and the database between them

One release yields two prepared deployments: one for the Databricks host and one for the standalone host
(SD-038 puts `host.platform` in the prepared deployment). They name the same release and the same stores
schema, so they share a scope. Each has its own subset (3.2), its own signer (3.3) and its own database
login. **Neither is told anything about the other**: no address, no key, no login, no list of its
operations. The database is the only thing they share, and the only boundary between them. A host never
calls the other.

### 3.2 Operation subsets

**Declared in the application, chosen by the operator.** The application document gains `subsets`: a
map from a subset name to the operations and roles in it. The author knows which operations belong to
which entry point, and the application's CI checks it. The environment document gains `subset`, one name
from that map, which the operator chooses and the environment digest pins. An environment can only pick a
subset; it cannot add an operation or a role. An application that declares no `subsets` is served whole,
as today, and an environment that names a `subset` for it is refused.

```json
"subsets": {
  "staff":    {"operations": ["…"], "roles": ["…"]},
  "outside":  {"operations": ["…"], "roles": ["…"]},
  "detached": {"operations": ["…"], "roles": ["…"]}
}
```

At load, the host refuses a subset that names an operation or role the release does not declare, an
operation no role in the subset may call, or a job function, hook or `joined` operation outside the
subset. It refuses an environment whose roster, `groupRoles`, invitation allowance or issuer roles name
a role outside the subset.

**Enforced in the one existing path.** The deployment loader cuts the release's operations, grants, hooks,
job functions and channels to the subset before anything is built from them. Every later part (the
operation registry, the gate, entitlements, the agent tools, the MCP surface) sees only the subset. A call
for an operation outside it finds nothing, and gets the same not-found answer, byte for byte, as an
operation the release never declared, with the same audit. There is no second check that could disagree
with the first. SD-038's "is this operation served here" is a lookup in that registry. A realtime channel
is served on a host only when one of its audience roles is in the subset.

**The third subset in CI.** The detached entry point is an ordinary Databricks deployment that picks the
`detached` subset, with one signer and no standalone host. Batten checks every declared subset when it
prepares a deployment, whichever subset that deployment picks, so a broken `detached` subset fails the
staff deployment's preparation too. For the application's own rules (for example, that no operation in
`detached` reads internal records), a read-only command prints each subset as the loader resolves it:
`batten-databricks subsets BUNDLE DIRECTORY --json`. The application's CI asserts its rules against that
output. Batten does not know what the application's records mean.

### 3.3 A signer per host

UMF's configuration replaces `identityHostLogin` and `identityBatchLogin` with a list of **signers**
(section 5). Each signer has a name, one or two logins, the kinds it may sign, the subject prefixes it may
sign for, and the in-app roles it may sign. Each key belongs to exactly one signer. A value verifies only
when the key's signer has the session's login, the value's kind, a prefix of its subject, and every role
it names. For the release this record serves:

| Signer | Logins | Kinds | Subject prefixes | Roles |
| --- | --- | --- | --- | --- |
| `staff` | the App's password login (SD-035 5.2) | `person`, `batch` | `workspace-user:` | the staff subset's roles |
| `outside` | the standalone host's login | `person` | the prefixes SD-039 mints for its issuers (`invited:` if it mints SD-034's ids) | the roles its issuers may hold (SD-034's issuer per role) |

A compromised standalone host holds the `outside` key and the `outside` login only. A value it signs for
a `workspace-user:` subject, for a staff role, or as the batch identity does not verify, so every row rule
denies and every UMF call refuses. A stolen `staff` key used on the `outside` login does not verify
either.

**Batten's part.**

- The environment names its `signer`. At start the host checks that `session_user` is one of that
  signer's logins and that its key verifies as that signer, by a probe that signs a reserved subject (the
  signer's first prefix and 32 zeros, which no person is ever given) and reads back the signer's name from
  UMF's session function. A key of another signer refuses the start with one line naming both signers.
  The start log names the signer, the key id and the fingerprint.
- Each audit frame of a table call carries `signer` beside `subject`, so a value can be traced to the host
  that signed it.
- `tables-migrate --install` takes one key target per signer (`--key SIGNER=TARGET`, where a target is a
  Databricks secret or a file readable by its owner only), generates one key per signer, writes each only
  to its target and to UMF's key table, and prints only each signer's key id and fingerprint, as SD-035
  3.2 does for one. Key changes take the signer: `--add-key SIGNER=TARGET` and `--remove-key KEY_ID`.
- Each host reads its key as it reads every other secret (`BATTEN_IDENTITY_KEY`, SD-038).
- Batten keeps one code path over a list of signers. A `0.1` installation, which has none, is read as one
  signer with its two logins, every kind, every prefix batten mints and every role. Nothing in an existing
  installation changes.

**The database login of the standalone host** is whatever SD-038 connects with, provided it passes UMF's
login checks: no superuser, row-security bypass, role creation or replication, and no path to a key
reader. If the service principal's Lakebase role passes them, it is used, and no password exists. If not,
the operator makes a password login as SD-035 5.2 does for the App. The workspace run (section 8) finds
out which.

### 3.4 The standalone host signs no batch identity

A batch value reads every row, so a host that may sign one can read everything, whatever its people may
do. The `outside` signer therefore has the `person` kind only (question 2). On a host whose signer has
no `batch`:

- the gate reads CONTRACT-035 entitlement rows as the signed person. The host refuses to start unless the
  installed policy of the entitlement record lets the person role read rows whose `subject` is the signed
  subject. No groups are signed there, so rows for groups do not apply;
- a deployment that requires `batch_tables` is refused at load;
- the start probe of 3.3 signs a person, not the batch identity;
- jobs, including `joined`, run on Databricks as today, as the `staff` signer's batch identity.

### 3.5 One ledger and audit

Both deployments name one stores schema and one release, so they already write one audit, one identity
store (pins, invitations, `people_seen`) and one relay. First admission is `INSERT … ON CONFLICT DO
NOTHING` with its audit row in the same transaction, so two hosts admitting one person at once write one
row.

The permission ledger is shared but written only from the staff side. Approvals change what the staff
host may do (egress, secrets, jobs), and the ledger's key is in the host process, so a host that may
append to the ledger can forge an approval. `stores-migrate` therefore takes the standalone host's login
as `--person-only-login`, made a member of a second runtime role that has every grant of the first except
that the permission ledger is `SELECT` only. Requests, decisions and revocations are written by the
operator's `permissions` command, the approval application and the staff host.

What stays shared without a row-level split is in section 4 and question 3.

### 3.6 Removal acts on both hosts at the next call

The identity store gains one row per scope, `identity_epoch (scope, generation)`. Every write that ends or
narrows an admission (an admission removed, an invitation revoked, a role taken away), from either host or
from an operator command, increases `generation` in the same transaction. On each admitted call the gate
reads the row once, by primary key. When the generation has changed since it last read, the host drops
every held admission and reads the person's admissions again. So a removal written by either host is seen
by both at their next call. A session stream or an agent turn asks at its next event or 15-second
heartbeat (SD-022 3.5) and ends there.

This replaces the 60-second hold for invited people on both hosts. Removal from a workspace group still
takes up to 60 seconds, as the owner decided for SD-035 3.5; only the Databricks host admits by group.

### 3.7 Realtime across hosts

The relay already crosses hosts: both write and poll `realtime_events` under one scope, and each host's
broker delivers to its own subscribers after its own access check. **This part is a scripted check,
plus two changes:**

- a message to one person names the permanent id, and subscribers are held by it, on both hosts. Today a
  subscriber on the Databricks host is held by its login name, which the other host never sees;
- a channel is served only where one of its audience roles is in the subset (3.2).

The check runs two hosts on one database and asserts that a message published on each is delivered on
the other within two poll intervals, and that a message to one person reaches only that person.

### 3.8 Migrations once, and the version both hosts run against

Migrations run only from operator commands in the operator profile, as today. Neither host kind
migrates, and SD-038's host has no migration command.

Both hosts check at start already (section 2). With two hosts, one may still be running the old release
after the operator migrates for the new one. The read of 3.6 therefore also reads the installed table
model's source digest, in the same statement. A host whose release's digest differs answers every call
with the uniform `503` (`unavailable`) and fails readiness, until it is deployed again with the new
release. The upgrade order is: migrate, then deploy both hosts. Additive store migrations do not stop a
running host, as today.

## 4. What it does not cover

- **The database trusts each host for its own people.** A compromised standalone host can act as any
  outside person, with any role its issuers may hold. It cannot act as a staff person or as the batch
  identity.
- **The batten stores are not split by host.** A compromised standalone host can read every realtime
  message while it is kept (30 seconds), append audit rows that name any actor, write invitations and
  admissions, and read the permission ledger. It cannot change or delete an audit row, or append a ledger
  event. Splitting the stores by host needs row rules on them, which they do not have (question 3).
- **Platform administrators can read every key.** On Lakebase, members of `databricks_superuser` can read
  both keys and sign as anybody (SD-035 5.1). Nothing here changes that.
- **Group rules.** The `outside` signer signs no groups. When UMF signs groups (SD-035 slice 7), signers
  need group prefixes too.
- **Adding a third host** to an installation changes its configuration. Unless UMF allows an additive
  signer change (section 5), that means installing again.

## 5. What UMF changes

UMF's signed identity profile gains signers. This also answers UMF issue 335 (two host logins, so a
password can rotate without an outage): each signer may name one or two logins.

- **Configuration.** `identitySigners` replaces `identityHostLogin` and `identityBatchLogin`: 1 to 8
  signers, each `{name, logins, kinds, subjectPrefixes, roles}`, with 1 or 2 logins, a non-empty subset of
  `person` and `batch`, 1 to 16 prefixes and roles from `applicationRoles` (or every role, written
  `"*"`). No two signers share a login. At most one signer has `batch`, unless a signer is `batch` only,
  as `identityBatchLogin` is today. Every login gets today's checks.
- **Keys.** `umf_identity_keys` gains `signer`. One or two keys are active per signer. The key commands
  take the signer.
- **Verification** adds, after today's step 6: the key's signer must have the session user as one of its
  logins (in place of today's step 7), the value's kind, a prefix of its subject, and every role it names.
  New causes: `wrong-signer-login`, `wrong-signer-kind`, `wrong-signer-subject`, `wrong-signer-role`.
  The rule functions are unchanged in behaviour: a refusal is no access.
- **The session function** returns the signer's name with the kind, subject, roles and groups.
- **Profile.** The value's format does not change. The configuration does, so it is a new profile,
  `umf.signed-identity/0.2`. A `0.1` installation keeps working as it is.
- **Open for UMF:** whether a signer can be added or removed by an additive migration instead of a new
  installation.

**It needs a UMF release** (and its `umf-migration-runtime` asset, ADR-025 decision 2) before batten can use
it, and the owner tags it (question 1). UMF's side is about 4 to 6 days: configuration, codegen of the
functions, install and inspection checks, signer key commands, fixed examples and the conformance list.

## 6. Seams with SD-038 and SD-039

Taken as given; if either record decides otherwise, this one changes.

- **SD-038** puts `host.platform` in the prepared deployment, and G12 adds `subset` and `signer` there.
  Both host kinds load a deployment with one loader and serve it through one gate and one registry. The
  standalone host reads `BATTEN_IDENTITY_KEY` with its secret reader, connects with one login for the
  tables and the stores, and never migrates.
- **SD-039** gives the host `(issuer, subject)`; the host maps it to an actor through SD-034's admissions,
  whose permanent id is minted under a prefix the `outside` signer lists. Each registered issuer lists the
  roles its people may hold, and those roles are the signer's roles. The standalone host holds no person
  token.

## 7. Acceptance

In CI, in the native job on pgserver PostgreSQL 18, two hosts on one database, each with its own subset,
signer, key and login:

1. **Subset refusal.** An operation in the release but outside a host's subset answers exactly as an
   undeclared operation does, on each host; `batten-databricks subsets` prints each subset; a subset
   naming an undeclared operation is refused when any deployment is prepared.
2. **A forged cross-host signature is refused by the database.** On the outside login, with the outside
   key: a value for a `workspace-user:` subject, one with a staff role, and one of kind `batch` each read
   no rows by direct SQL and are refused by the session. The staff key used on the outside login is
   refused. A host started with the other host's key refuses to start.
3. **Removal on one host acts on the other at the next call.** An outside person removed by a staff
   operation is refused on the standalone host at their next call, and their open stream ends at the
   next heartbeat.
4. **Realtime crosses hosts**, in both directions; a message to one person reaches only them.
5. **Migrations run once.** The operator command migrates; neither host migrates at start; a host whose
   release differs from the installed model refuses to start, and a running one answers `503` after the
   migration until it is deployed again.

Also: the standalone host's login cannot append to the permission ledger; audit frames name the signer;
a `0.1` installation serves as before.

Until SD-038's host exists, the second host in these tests is a second Databricks host deployment with
its own subset, signer and login. When it exists, the same tests run with one host of each kind.

## 8. What only a workspace can prove

On the dev workspace, with a scratch Lakebase project deleted afterwards:

- whether the standalone host's service principal role passes UMF's login checks, or a password login is
  needed;
- that the platform's event triggers leave the signer columns and the second runtime role as UMF's and
  batten's checks expect;
- removal and realtime between an App and a host outside Apps, on Lakebase's public path, with their
  real latency;
- a rolling upgrade: migrate, then the not-yet-deployed host answering `503` until it is deployed.

A host on a container platform behind its own hostname is the subject of SD-038's own run. This record's
run can use SD-038's host from any machine on the public path, as the host experiments did.

## 9. Slices

| Slice | Content | Needs | Days |
| --- | --- | --- | --- |
| 0 | This record | — | 1 |
| 1 | Subsets: the documents, the loader's cut, channels by role, refusals, `subsets` command, acceptance 1 | acceptance of this record | 2 to 3 |
| 2 | Two-host test harness on one database (two Databricks deployments), relay check and permanent ids for realtime (3.7), acceptance 4 | slice 1 | 2 |
| 3 | Removal and version across hosts (3.6, 3.8): `identity_epoch`, the per-call read, `503` on a changed model, acceptance 3 and 5 | slice 2 | 2 to 3 |
| U | UMF signers (section 5), and its release | owner's tag (question 1) | UMF 4 to 6 |
| 4 | Signers in batten (3.3): UMF bump, start check and probe, `signer` in audit, per-signer keys in `tables-migrate`, acceptance 2 | U | 3 to 4 |
| 5 | Person-only signer and stores (3.4, 3.5): entitlement reads as the person, `batch_tables` refused, `--person-only-login` | slice 4, question 2 | 2 to 3 |
| 6 | The same tests with SD-038's host as the second host | slice 5, SD-038, SD-039 | 1 |
| 7 | The workspace run (section 8) | slice 6 | 2 |

Batten: 15 to 19 days, plus UMF's 4 to 6. Slices 1 to 3 need nothing from UMF, SD-038 or SD-039 and can run
now. Slices 4 and 5 wait only for UMF. After SD-038 and SD-039 land, slices 6 and 7 remain: about 3 days.

**Shared ground.** Slice 4 moves UMF's version, which changes every host lock under
`hosting/locks/`, `scripts/host_locks.py`'s output and the ADR digest tables. It is done after the lock
work in flight has merged, and is announced first.

## 10. Questions for the owner

1. **Will the owner tag a UMF release with signers (section 5), which also closes UMF issue 335?**
   Recommendation: yes, one pre-release after UMF's change is merged and reviewed, with the owner asked
   again with the review's result before the tag, as for SD-035.
2. **May the standalone host sign people only, never the batch identity (3.4)?** It costs the application
   one read rule on its entitlement record and no `batch_tables` on that host. Without it, a compromised
   standalone host reads and writes every row as the batch identity, and a key per host protects
   nothing. Recommendation: yes.
3. **Accept that the batten stores are shared without a split by host (section 4)?** A compromised
   standalone host could read every realtime message for 30 seconds, append false audit rows and change
   invitations, but not write the permission ledger. A split by host needs row rules on the stores, about
   4 to 6 more days. Recommendation: accept for the first release; applications put no secret in realtime
   messages, and the split returns if outside hosts multiply.
