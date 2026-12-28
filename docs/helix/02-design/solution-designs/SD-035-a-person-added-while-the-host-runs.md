---
ddx:
  id: SD-035
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: SD-031
      kind: informed_by
    - id: SD-033
      kind: informed_by
    - id: batten.databricks-remaining-work
      kind: informed_by
---

# SD-035: A person added while the host runs, through UMF's shared person role

**Status**: Slices 0 to 6 are built and merged on UMF 0.10.24, and slice 6 ran on the workspace on
2026-12-23 with one person (5.2); slice 7 is not started. The Databricks sign-in changed on 2026-12-25
(question 16): the host signs in as the App itself; the changes are built in slices of their own. The text below section 5.1 was written before
the build and is kept as the design. The owner resumed one shared database role with a signed
person on 2026-12-21, after pausing it on 2026-12-18, and accepted that the database then no longer
separates people by role. This is option (b) of [SD-031](SD-031-people-added-after-a-table-install.md).
UMF's side is UMF's own SD-034, ADR-008 and CONTRACT-087; "UMF's SD-034" below always means that
record, not batten's SD-034, which designs admission by invitation. Its slice 1, the signer and the verifying functions, is merged and released in
`umf-v0.10.22`; batten pins `umf-v0.10.24`, which has every UMF slice this design needs. Batten is read at `501e4d8b`. The owner has answered the
questions in section 8 and those in UMF's SD-034 section 12.

## 1. The question

A person admitted at the gate must read and write UMF tables on their first call: no operator command,
no restart and no change of roles in the database. Today each person needs a database role of their own,
made at installation or by `tables-migrate --add-person` ([SD-033](SD-033-operator-adds-a-person-to-installed-tables.md)),
and the host learns of them when it starts again. The local host's people are fixed at `init`.

What is asked:

1. A person admitted a moment ago reads their own rows and none of another's.
2. A forged, stale or absent identity reads nothing.
3. Removal acts at the person's next call, or within 60 seconds for a workspace group (3.5, the owner's decision).
4. One audit row records each person's first admission, and each saved result names the signed person.
5. It works on the local host and on Lakebase as installed by the operator's runbook.

## 2. What exists today

Paths are in `packages/batten-local/src/batten/`.

- **One role per person.** `people` in the installation row maps a subject to a role. The runtime login
  may `SET ROLE` to each one. An `owner` row rule compares a stored role name with `CURRENT_USER`.
- **The registry is fixed at start.** `HostedTables` (`umf_postgres/hosted_tables.py`) reads `people`
  and `people_added` once and builds UMF's `SessionPolicy`. The provider asks it for a session by subject
  (`umf_postgres/__init__.py`, `for_identity`). An unknown subject is refused.
- **Applications see role names.** The host hands each application a map from role to subject, because
  owner columns hold role names.
- **The Databricks gate** admits by roster or by an admitting group (SD-022). With UMF tables a group
  admits only people the operator added (SD-033, CONTRACT-001 rule 9).
- **The local host** takes its people from the application's `people` at `init`.

## 3. The design

### 3.1 Two profiles, chosen at installation

A table installation is either **per-person**, as today and the default, or **shared**. The choice is
made when the tables are installed and recorded in the installation row. Nothing converts one into the
other: an installation that should be shared is installed again (question 2, answered). The per-person profile, SD-033's command and the approval example do not change.

### 3.2 Installation on the shared profile

`tables-prepare` and `tables-migrate --install` take the shared profile from the UMF configuration. The
installer, as the provisioning identity:

- creates the owner, person and batch roles, and no role for anybody;
- grants the runtime login `SET` on the person role and the batch role, and nothing else;
- generates a signing key and writes it straight to two places: UMF's key table, as a bound parameter,
  and the host's secret store (a Databricks secret on that host, a file
  readable by its owner only on the local host). **The key is never printed or logged**, because on
  Lakebase the installer runs as a job whose output is kept. The command prints only the key's id and a
  fingerprint, a SHA-256 digest of the key under a fixed label, from which the key cannot be recovered;
  the host logs the same fingerprint at start, so the operator can see that both hold the same key. If either
  write fails, nothing is committed and the command refuses. Before the key table is written, the installer
  checks the session's logging settings and refuses with UMF's `identity-key-logged` if a statement,
  duration, sampled or error log line could carry the key; it does not change the settings, which the
  installing identity on Lakebase may not do (5.1);
- runs UMF's checks, including that the runtime login, the person role and the batch role cannot read the
  key.

`people` is empty and `--add-person` refuses with `shared_profile`. A key change is a second command
with UMF's two-key rotation: add the new key, switch the host, remove the old one. It too writes the key
only to the two stores and prints only the fingerprint.

### 3.3 One call

1. The gate admits the person, as today. Its answer is the subject, the declared roles, and the groups.
2. The provider opens a UMF session under UMF's shared policy, which names the person role and the batch
   role and no people.
3. Inside the transaction UMF reads the connection's facts and the host signs a statement: kind `person`,
   the subject and the declared roles. It signs no groups until group rules exist (slice 7): no rule can
   read them before then, and a host refuses to serve a shared installation that maps any group to a
   role, so a release that brings group rules cannot be served until signing groups is revisited.
4. UMF checks the value before the operation and at the end. Row rules verify it and treat anything else
   as no access.
5. Batch work signs kind `batch`. A person's value never satisfies a batch rule.

The subject is a permanent id that is never given to another person, and never an email address
(question 1, answered): the workspace user id for workspace people, and an id the host mints for people
admitted by invitation, each under its own prefix so the two never collide: `workspace-user:<workspace
user id>` and `invited:<32 hex>`. Batten defines the two prefixes in one place (`WORKSPACE_PERSON` and
`INVITED_PERSON`), shared with the invitation path. Owner columns hold it, so the
application's map from role to subject is no longer needed on this profile, and CONTRACT-035 access rows
can be written for a person before their first visit.

### 3.4 First admission

The host keeps one row per subject in the identity store: the table `people_seen` of the stores
binding's `identity` component (subject, first admission time, the admitting path), beside the login pins
and the invitations, not a schema of its own. At the gate, on every door (roster, group, invitation), a
call from a subject with no row writes the row and a required audit row `identity:first_admission` with
the subject and the path, in one transaction. If either write fails, neither is kept and the call is
refused with the uniform refusal (`audit_unavailable`); a later call tries again. A repeat call writes
nothing. The row is not a grant: removing it changes nothing but the next audit.

### 3.5 Removal

Only the host signs, and it signs only for a person the gate admits on this call. So removal acts where the
gate learns of it. The owner decided this on 2026-12-21 (question 3):

- a roster change, or a person the host itself admitted and then removed or whose invitation was
  revoked: the next call;
- removal from a workspace group: within the 60 seconds of SD-022, because the gate reads groups with the
  person's own token at most once a minute.

A value lives one transaction, so an open transaction keeps its access until it ends.

### 3.6 Saved results and receipts

UMF stores each saved result under the signed kind and subject. An audit frame's `actor` stays the
subject the gate admitted, as on every host; each frame of a table call on a shared installation also
carries the signed subject as the attribute `subject` (CONTRACT-001). A retry after the person's groups
changed is refused, as today.

### 3.7 The Databricks host

On a shared installation SD-022's group path admits anybody in an admitting group, with no
`people_added` row, and CONTRACT-001 rule 9 does not apply. The runtime login is checked at start as
SD-033 3.1 checks it, and must also be unable to read the key. On Lakebase that login is the App's own
service principal, made with `databricks_create_role`, signing in with a credential the App mints; the App
has no database resource (question 16).

### 3.8 The local host

On a shared installation the tables no longer limit who the local host can serve. A person its gate admits
after `init`, by a new development identity or later by invitation, reads and writes on their first call,
with no new data directory and no change to the tables.

`init --shared` (`LocalRuntime.initialize(shared=True)`) installs the tables on the shared profile with
no people, a host login that may act as the person and batch roles only, and a new key, written to the
key table and to `identity-key` in the data directory, readable by its owner only; the host refuses to
start if the file's permissions are wider. Without the flag nothing changes, and an existing data
directory is never adopted. A development identity has no platform id, so the host mints one,
`local:<32 hex>` (`batten.contracts.LOCAL_PERSON`), the first time it opens with that identity, and keeps
it in `deployment.json`: stable for the data directory, never a name that could pass to somebody else.
Only the local host signs a `local:` id; a Databricks host refuses one. An invited person signs as their
`invited:` id, as on Databricks. The data directory's stores schema holds `audit` and `identity` even
without invitations, and the first admission is committed there with its audit frame in one
transaction, as in 3.4.

### 3.9 What it does not cover

- **The database trusts the host.** A wrong subject from the host shows one person another's rows. Code
  in the host process that can read the key can sign as anybody. PostgreSQL's logs show the shared role.
  UMF's SD-034 section 8 states this; the owner accepted it.
- **On Lakebase, platform administrators can read the key** and so sign as anyone (5.1).
- **Group rules and `currentPrincipal`.** UMF's first shared release refuses `memberOf`, `memberOfRole` and
  `currentPrincipal`. Until UMF's slice 5 and a Weft release (its slice 6), a shared model uses `owner`,
  `allow`, `deny`, `via` and `related` rules, and a command takes the owner column as a parameter that the
  host fills with the signed subject. The approval example uses both, so it stays per-person, and the
  shared profile is tested with a model of its own.
- **The login is the App.** On a shared installation the login is the App's principal, so replacing the App
  changes the login. UMF 0.10.24 does not accept a changed `identityHostLogin` as an upgrade (its compiler
  answers `TABLE_MIGRATION_UNSUPPORTED`, "Changing module, namespace or trusted role configuration requires
  a separately qualified migration"), so until SD-040's signers (UMF `0.2`) replacing an App means installing
  again. On a shared installation no database resource is attached to the App: a resource that makes the role
  gives it `REPLICATION` (5.2, finding 1), and an attached one is not trusted. Whether installations with a
  database role per person should also stop using the App's database resource is an open question for the
  owner, and nothing here decides it; they sign in as they do today.

### 3.10 How application code receives the caller's permanent id

An operation's execution and a hook read it as `OperationCall.person_id`, a `str | None`. The runtime
sets it in one place, where the host invokes an operation (`Host.invoke`, which `invoke_scoped` also
reaches), from the host's identity service: one public method, `PersonIdentity.permanent_id(actor)`.
It replaces whatever the caller or a transport passed, so it cannot be forged, and a hook's
`proceed` keeps it. The signer calls the same method, so the subject signed for a call and
`call.person_id` are the same string.

- It is `None` for a batch or service actor, for an identity service without the method, and, when
  this is merged, on an installation with a database role per person, where the host signs nothing
  and `permanent_id` returns `None`. [SD-042](SD-042-which-id-a-grant-names.md) slice 1 sets it
  there too; until that lands, code written for both profiles must not take `None` there to mean
  anything but "not set". On a shared installation a person's call that reaches
  application code always has it, because the gate refuses a person who has none (`no_permanent_id`).
- Each host returns the id from one method, but the string is made in three places, one for each kind
  of person: `workspace-user:<digits>` in `_admission.permanent` for a person on the Databricks
  roster, `invited:<32 hex>` in `invitations/_values.py` when an invitation is accepted, and
  `local:<32 hex>` in `umf_postgres/local/_local_shared.py` for a local development identity. Code
  compares the id by equality and never parses it.
- It is not on `Actor`, which is made before admission, and the host's identities object is never
  handed to application code.
- The workspace id keeps its form, `workspace-user:<workspace user number>`, and may be shown to an
  outside person. The owner decided this on 2026-12-25 ([SD-042](SD-042-which-id-a-grant-names.md) section 6): it is not an email and not
  a credential, it is not secret, and no opaque id is made.

## 4. What UMF builds

UMF's SD-034 slices 2 to 4 make its first shared release: the installation profile and its checks, the
shared session policy with signing in the Python driver, and saved results by subject. Slice 5 (group
rules) and slice 6 (Weft's `currentPrincipal`) follow; slice 7 runs on Lakebase. UMF builds no conversion
slice (question 2). Batten can use each UMF slice only after a UMF release
that the owner tags.

## 5. Slices

| Slice | Content | Needs | Days |
| --- | --- | --- | --- |
| 0 | This record, and the status lines in SD-022, SD-031, SD-033 and the roadmap | — | 1 |
| L | An early check by hand on a scratch Lakebase project (5.1) | the owner's answer to question 6 | 1 |
| 1 | Shared installation (3.2): profile, key, grants, checks, key rotation | UMF release with slices 2 to 4 | 4 to 5 |
| 2 | Signing per call (3.3, 3.6) on the provider, batch work, receipts | slice 1 | 3 to 4 |
| 3 | First admission and its audit row (3.4), removal (3.5) | slice 2 | 2 to 3 |
| 4 | Databricks host on a shared installation (3.7), CONTRACT-001 | slice 3 | 2 to 3 |
| 5 | Local host (3.8) and a shared test model with native and browser tests | slice 2 | 2 to 3 |
| 6 | A run on Lakebase as the runbook installs it | slices 4, 5; UMF slice 7 | 2 |
| 7 | Group rules and `currentPrincipal` on the shared profile | UMF slice 5, Weft release | 2 |

### 5.1 The early check on Lakebase

UMF's slice 1 is released (`umf-v0.10.22`), so its verifying functions and key table can be tried on
Lakebase before anything else is built, as SD-031 6.1 tried the role statements. As the provisioning
identity, in a job on a scratch project: install slice 1's key table and functions with a fabricated key;
then check that the platform accepts `SECURITY DEFINER` functions in `plpgsql` with a fixed `search_path`;
which roles the platform's event triggers grant on the key table, and whether the installer can revoke
them; that the runtime login, the person role and the batch role cannot read the key; that the person role
can read its own backend's `virtualxid` lock in `pg_locks`; that the fixed examples verify and every bad
value is refused; and that a rule calling the functions keeps one verification per query. The owner allowed
it on the dev workspace on 2026-12-21 (question 6), on one scratch project that is deleted afterwards. It answers UMF's question about managed services early,
and its findings go into slice 1 here and UMF's slice 2.

**It ran on 2026-12-22**, on a scratch project with PostgreSQL 18.7, as one job, with the key table, the
functions and one table of a small model compiled by UMF's slice 2 draft; the project was deleted and
purged afterwards. What held: every statement installed, `SECURITY DEFINER` functions in `sql` and
`plpgsql` with a fixed `search_path` included; the platform's event trigger granted on the data table and
the installer's revoke left the key table with the owner's rights only; the runtime login could switch to
the person and batch roles only, and neither it nor they could read the key; the six fixed examples
verified; the person role read its own `virtualxid` lock; a person saw only their own rows and could not
insert one for another; no value, a forged value and a batch value as a person saw nothing; a person's
transaction switched to the batch role saw nothing; a signed batch identity saw every row; the rule
verified once per query; a bad value raised `28000` from the session function. Statement logging is off
on the platform (`log_statement` none, no duration logging, no parameters on error) and the provisioning
identity may not change it, so it can neither turn it off nor on; the server log could not be read. **What
did not hold as written:** the platform's role `databricks_superuser`, which is not a PostgreSQL
superuser, can still reach the key. On Lakebase the operator therefore names it in UMF's
`identityKeyReaders`, or the installation is refused as `identity-key-exposed`.

That is a trade-off the owner should see plainly. Every member of `databricks_superuser` can read the key
and so sign as any person: the platform's administrators, and the installing identity, which is a member
of it (SD-031 6.1). The run did not ask by which path the role reads the table. The table's grants named
the owner only, and the role is not a member of the owner role, so in PostgreSQL the path that remains is
the predefined roles `pg_read_all_data` and `pg_write_all_data`, which the role is taken to hold; a later
run checks this with `pg_has_role`. The runtime login must not be a member of `databricks_superuser`, of
those predefined roles or of any role in `identityKeyReaders`; CONTRACT-087 requires the installation to be
refused if the login can reach the key, and UMF's slice 2 adds that check by the login's name.

The run had limits. The statement log and the server log could not be read, so that the key is not logged
is inferred from the settings, not observed. `pg_stat_statements` is not installed there. The installer
cannot turn statement logging off, so before any key is written, the first one at installation included,
UMF reads the session's logging settings and refuses when a log line could carry the key. UMF's slice 2
adds this to CONTRACT-087, which until then let the operator either turn logging off or treat the log as
secret. A reader of the key can sign as the batch identity as well as any person. The run used the unmerged draft of UMF's
slice 2, and no host was running: the job played the host's part.

### 5.2 The run on the workspace (slice 6)

Superseded for the Databricks host by question 16; the password login stays only for PostgreSQL that is
not Lakebase (SD-038). What follows is the dated record of the 2026-12-23 run.

**It ran on 2026-12-23** on the dev workspace, from main at the merge of the slice 5 work, with UMF
0.10.24, one person and the fabricated notebook model of the native tests. A scratch Lakebase project
(PostgreSQL 18), a secret scope and one App were made for it and deleted afterwards; each was listed again
to show it was gone. The database steps ran as the operator in one-off serverless jobs, because Lakebase
does not answer outside the workspace. Two people were not run: that two people see only their own rows is
shown by the native tests (section 6), not on the workspace.

**Four findings change the runbook.**

1. **Lakebase gives an App's login `REPLICATION`.** The role it creates for the App's service principal,
   when the App has a database resource, has the attribute, and the operator cannot remove it: `ALTER ROLE
   ... NOREPLICATION` as the provisioning identity is refused (`42501`), and the roles API has no field for
   it. UMF refuses such a host login (`identity-login-invalid`), rightly: a replication login can stream
   every committed change, the key's row included, and so sign as anybody. UMF is not loosened.
2. **The platform's event triggers grant on every new table.** They give `SELECT` to `databricks_gateway`
   and `databricks_reader_<database oid>`, and sometimes every right with grant option to
   `databricks_superuser`; on a new schema, usage to those and create to `databricks_writer_<oid>`. The
   functions are not `SECURITY DEFINER`, so the grantor is the table's owner, and UMF's install revokes them
   on the key table itself: afterwards its grants name the owner only, and `identity-key-exposed` did not
   fire. Naming the reader or gateway role in `identityKeyReaders` would let all of it sign as anyone; it is
   not needed and not done.
3. **`umf-migration-runtime` is not on PyPI.** It is a release asset of the UMF release; the job installed
   the wheel after checking it against the release's `SHA256SUMS`.
4. **Serverless jobs abort intermittently** on an OpenSSL self-test inside psycopg's binary build (about
   half of the jobs here, at random). The work is idempotent and a second run passed each time. Pointing
   OpenSSL at an empty configuration did not help.

**The design that ran (option A, question 15).** The operator turns on the project's PostgreSQL password
logins (`enable_pg_native_login`, off by default), and as the provisioning identity creates one login with
`LOGIN` and nothing else: no replication, superuser, createrole, createdb or bypassrls. The password goes
only into an App secret, as the whole connection string with `sslmode=verify-full`. The App has **no
database resource**: removing it deleted the App's replication role from the project, and keeping it would
leave the App's own identity able to read the key. The deployment uses the DSN binding with
`"identity": "shared"`; that login is `identityHostLogin` and the stores' runtime login (`stores-migrate`
and `tables-migrate --login`). Provisioning used `BATTEN_PROVISION_DATABASE_URL` with the operator's minted
token, since `BATTEN_PROVISION_USER` needs a Lakebase pin. No batten code changed.

**What held.** The install wrote the key to the secret scope and printed its id and fingerprint only. The
roles that can reach the key table are `databricks_superuser`, the owner role and the provisioning identity;
the host login cannot. The host (`python -m batten.hosting.databricks`) started with the key only in
`BATTEN_IDENTITY_KEY` from an App secret; the person signed in, added a note and listed it, and a note owned
by another id was refused. After two restarts with a fresh runtime, and four more deployments, the same
permanent id read all its rows, and `people_seen` held one row for it with one `identity:first_admission`.
A roster naming only another, fabricated person, with no admitting group, refused every call. A different
key refused the start (UMF: `not-signed`), and no key refused it with `BATTEN_IDENTITY_KEY required`.
Neither key nor the password appeared in the App's logs, the eighteen audit rows, the App's listing, its
deployments, `app.yaml` or any response; the App's command line names only the bundle and the deployment.

**Rotating the password** is a short outage. After `ALTER ROLE ... PASSWORD` and the new secret, every call
to the running App answered a uniform `503` (`unavailable`): it opens a connection per call and reads the
secret at start. A new deployment served again about 27 seconds later. Without an outage it would need two
host logins, and UMF's configuration names exactly one; that is a question for UMF. A job of the deployment
needs the same secret as `BATTEN_DATABASE_URL`; installs and upgrades run as the provisioning identity.

**Two small batten faults it showed.** A standalone deployment of a shared installation was refused when the stores
binding was its only capability, so the run declared an empty `messaging` list; that made it composed, and
it then needed the `permissions` and `messaging` stores and a ledger key. A key that is not the installation's stops the start with an unhandled traceback
where every other refusal prints one line. Both are fixed: the stores binding alone is enough, and a key that is not the installation's stops the start with one line.

Slices 1 to 6 meet section 1 for models without group rules. Slice 7 is needed only by an application
whose rules name a group.

## 6. Tests

On local PostgreSQL 18, with Lakebase imitated where SD-033 does so:

- a person unknown at installation reads and writes only their own rows on their first call, with no
  restart, and a second new person in parallel sees none of them;
- direct SQL as the runtime login with no value, a changed value, another key, an expired value, or a
  value from an earlier transaction reads nothing and writes nothing;
- the runtime login cannot reach the key or `SET ROLE` to anything but the person and batch roles;
- the first call writes `identity:first_admission` once; a failed audit write refuses the call;
- a person removed from the roster is refused at the next call; one removed from a group within 60 seconds;
- a retry after a restart returns the saved result and runs nothing twice;
- a per-person installation behaves exactly as before.

## 7. Contracts

CONTRACT-001 (who is admitted on a shared installation, first admission), CONTRACT-021 (a job's batch
identity) and CONTRACT-035 (access rows by subject) change with the slice that builds each part.

## 8. Questions for the owner

1. **What text names a person in rows?** Answered by the owner on 2026-12-21: a permanent id that is
   never reused, not the email address. The workspace user id for workspace people, and an id the host
   mints for invited people, with a different prefix.
2. **Convert existing per-person installations, or install again?** Answered by the owner on 2026-12-21:
   install again. Per-person stays supported and the default, and UMF builds no conversion.
3. **Must removal from a workspace group act at the next call, or is SD-022's 60 seconds enough?**
   Answered by the owner on 2026-12-21: 60 seconds for workspace groups, the very next call for everything
   the host records itself (the roster and invitations).
4. **May the host hold the signing key in its own process?** Answered by the owner on 2026-12-21: yes. The
   host loads it from the secret store at start. A separate signing service can come later without changing
   rows.
5. **Will the owner tag a UMF release after UMF's slice 4, and a Weft release for slice 7?** Answered by the
   owner on 2026-12-21: one UMF pre-release after UMF's slice 4 is merged and reviewed, and the owner is asked
   again with the review's result before any tag. Weft only when an application needs group rules.
6. **May the early check (5.1) and slice 6 run on the dev workspace?** Answered by the owner on 2026-12-21:
   yes, on a scratch Lakebase project that is deleted afterwards.
7. **UMF's question 1, answered by the owner on 2026-12-21:** a signed value works only in the one
   transaction it was made for.
8. **UMF's question 2, answered by the owner on 2026-12-22:** a row rule shows nothing for a missing or bad
   identity value and raises no error. UMF calls still get the error from the session check.
9. **UMF's question 3, answered by the owner on 2026-12-22:** the keyed hash is HMAC-SHA-256 built on
   PostgreSQL's own `sha256`; no extension is needed.
10. **UMF's question 4, settled for Lakebase by the hand check (5.1), whose result the owner accepted:** the
    operator names `databricks_superuser` in `identityKeyReaders`, and its members can sign as anyone. Other
    managed services are not checked.
11. **UMF's question 6, answered by the owner on 2026-12-22:** the host signs the in-app roles; the
    database maps no group to a role.
12. **UMF's question 7, answered by the owner on 2026-12-22:** a signed value is valid for 60 seconds by
    default and never above 300; an operator cannot raise the limit.
13. **UMF's question 8, answered by the owner on 2026-12-22:** a separate login for batch work is supported
    and not required.
14. **UMF's question 9, answered by the owner on 2026-12-22:** a retry after the person's groups changed is
    refused, as today. UMF's question 10 fell away with question 2.
15. **How does a Databricks App reach a shared installation, when Lakebase gives the App's login
    `REPLICATION` (5.2)?** Answered by the owner on 2026-12-23: a separate password login with no
    `REPLICATION`, the password only in an App secret, over `verify-full`. It ran in 5.2 and is the path for
    Apps on the shared profile. Rotating its password without an outage is open, with UMF.
16. **"Should the Databricks host sign in to its database as the App itself, so that no database password is
    stored?"** Answered by the owner on 2026-12-25: "Yes, switch now, before any lasting installation exists
    (recommended)". Both are quoted from the owner's item of 2026-12-25. The host mints a credential as the
    App's service principal. Question 15 stands as the 2026-12-23 answer; for the Databricks host it is
    superseded by this one.
