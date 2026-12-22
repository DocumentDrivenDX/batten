---
ddx:
  id: SD-031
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
    - id: CONTRACT-036
      kind: informed_by
    - id: SD-012
      kind: informed_by
    - id: SD-028
      kind: informed_by
    - id: batten.databricks-remaining-work
      kind: informed_by
---

# SD-031: Adding people to an installed UMF table set

**Status**: Rejected by the owner on 2026-12-17, and on hold. Nothing in it is built, and nothing should
be built from it. On 2026-12-18 the owner paused one shared database role with a signed person too, and on
2026-12-21 resumed it, as option (b) here, in [SD-035](SD-035-a-person-added-while-the-host-runs.md). For now the operator adds a person
to an application with UMF tables with one small command, close to option (c) here, and a group admits
only people the operator has added ([SD-022](SD-022-a-persons-groups-on-the-databricks-host.md)). The text
stays as the record of what was considered. It answers the question
[SD-022](SD-022-a-persons-groups-on-the-databricks-host.md) leaves open. Batten is read at `27d627a1`, and UMF at
the pinned `umf-v0.10.21`.

## 1. The question

A UMF table set gives each person a PostgreSQL role of their own. The people and their roles are
given when the tables are installed, and nothing adds one later. So today:

- **An operator** can add a person to the approved environment and redeploy. If the installation does
  not know that person, they pass the gate and every table call fails.
- **An application's administrator** can add nobody.
- **A workspace group** can admit nobody. SD-022 designs that, and refuses it for a release with
  tables, for this reason.

This design says how each of them can add a person with no redeploy and no change of the tables.

**The recommendation, in short:** the operator prepares spare roles ahead of time, with an approval.
When a new person is admitted, the host gives them the next spare role and records it where the host
cannot change it, so that role never goes to anybody else. Nothing that runs for a person creates a role
or a grant. UMF needs no change.

## 2. What the code does today

Paths under `umf_postgres/` and `hosting/` are in `packages/batten-local/src/batten/`. Paths under
`umf_access/` are in UMF, in `python/umf_access/src/`.

### 2.1 Installation

- `tables-migrate --install` takes a file with exactly `people` and `memberships`
  (`hosting/databricks/_data_commands.py:334`). `people` maps a subject to a role name.
- `provision_table_roles` (`umf_postgres/local/provision.py:42`) creates each role with no login and no
  special right. It grants the role the shared person role, so that it inherits the table rights, and
  any group roles that `memberships` names.
- `store` (`umf_postgres/local/_prepared_tables.py:130`) lets the runtime login `SET ROLE` to each
  person's role, inheriting nothing. It writes `people` with the bundle into one row,
  `batten_tables.installation`. The login can only read that row.
- `people` may name more subjects than the roster. The database does not compare the two. So an
  operator can already install roles for people who are not admitted yet, if they know them by name.

### 2.2 What can change afterwards

`tables-migrate` can also apply a prepared upgrade, change the tolerated lists, and grant the batch
role to the login. Both upgrade paths read `people` from the installation and write it back unchanged
(`umf_postgres/local/_prepared_tables.py:336`, `umf_postgres/local/tables.py:219`). **Neither adds a
person.**

### 2.3 One call

1. The gate admits the person from the approved environment.
2. The provider checks that the person's roles allow the operation (`umf_postgres/__init__.py:127`),
   then asks UMF for that subject's session (`:147`).
3. UMF looks the subject up in a registry that is fixed when it is built
   (`umf_access/unified/session_policy.py`). An unknown subject is refused: "subject has no grant for
   this session kind". Two subjects with one role are refused when the registry is built.
4. UMF sets the role for one transaction and checks it before and after the work.
5. The row rules compare the row with `CURRENT_USER`. An `owner` rule compares a stored role **name**
   (`crates/umf-codegen/src/deployment/mod.rs:2792`). The group rules ask which roles `CURRENT_USER` is
   a member of (`:2813`). No rule reads anything else the host could set.

The host reads the installation once, at start (`umf_postgres/hosted_tables.py:118`). It hands the map
from role to subject to the application once, also at start (`hosting/databricks/_stage.py:110`).

**The host decides whose role is used.** The login may act as any person in the installation. The
roles make the database enforce what each person sees. They do not protect against a host that picks
the wrong one. That is so today, and no option here changes it, except where it says so.

### 2.4 What UMF checks, and what it does not

- At install, upgrade and inspection, batten gives UMF the list of person roles. UMF accepts at most
  1,024, each distinct (`umf_access/lifecycle/roles.py:42`). Each must inherit the person role, must not
  reach the owner or batch role, and may have no special right and no right to administer a role.
- UMF checks the rights on the tables exactly. A right held outside the installed roles is
  refused, unless the operator named it in a tolerated list (`umf_access/lifecycle/privileges.py`).
- For each call it checks the role that call uses, and no other person's
  (`umf_access/lifecycle/correspondence.py:185`).
- **The installed state that UMF compares lists the owner, person, batch and group roles, and not the
  people** (`umf_access/lifecycle/witness.py:58`). So one more person's role changes no digest and needs
  no migration.
- Cursors and stored outcomes depend on both the registry's subject and the role
  (`umf_access/unified/outcome_values.py:47`). Changing either for an existing person would break their
  retries.

### 2.5 Lakebase

- Its event triggers grant three platform roles rights on each new table. The operator names them in the
  tolerated lists. A PostgreSQL event trigger does not fire when a role is created, so creating one
  adds nothing to those lists. This is not one of the results in 6.1. It was seen in an extra run on the
  same project, with a second role added in the same way: the rights on tables and schemas were the same
  before and after, and a table upgrade then passed.
- The rehearsals installed UMF tables with person roles there. They are not a recorded run. The same
  identity can create another role later, with the same statements (6.1).
- The database can be reached only from inside the workspace, so the operator's commands run as a job
  there.
- The shared person role can be granted only by an identity that administers it, which is the one that
  created it. So the same operator identity that installed the tables has to add roles. Whether another
  can be given that right on Lakebase is not known.

## 3. What any answer must keep

1. Deny by default. A person with no role of their own reads nothing.
2. Only the operator's identity creates a role or a grant, and only with an approval. The person's own
   token is used to read who they are, and for nothing else (SD-028).
3. The database still keeps one person's rows from another, and records still say who did what.
4. A role that a person has had is never given to somebody else, because stored rows name it.
5. An upgrade of the tables checks every role, also those added later.

## 4. Options

### 4.1 Compared

| | (a) Roles for named people, at install | (b) One role per group, and identity set per call | (c) A role made after install, on request | (d) Access rows, with few roles | (e) Spare roles, given out at admission |
| --- | --- | --- | --- | --- | --- |
| **UMF needs** | Nothing | A new kind of rule, a new session policy and new receipts. A release | Nothing | Nothing if its rules are given up, else as (b) | Nothing |
| **Batten needs** | A way to admit them without a redeploy | A large change, and a migration of every stored role name | A command, a queue of requests, and a running host that notices | Its own checks in place of the database's | A command, a row for each person given a role, and a running host that notices |
| **Tether needs** | Nothing | Nothing | Nothing | Nothing | Nothing |
| **Isolation between people** | As today | Weaker. The database believes a value the host sets | As today | Lost in the database. Only the host keeps people apart | As today |
| **Who did what, in the database** | As today | Only the group, unless UMF records the value | As today | Only a shared role | As today. The role's person is in the assignment row |
| **UMF's checks** | All kept | Must be designed again | All kept | Pass, but protect less | All kept |
| **Deny by default** | Yes | Only if a missing value denies | Yes | Yes, in the host | Yes. With no spare role, refused |
| **Works on Lakebase** | As install does | Not known | Its statements do, for one installing identity (6.1) | Probably, not tried | Its statements do, for one installing identity (6.1) |
| **Who acts** | Operator, at install | Operator at install, then nobody | Operator, once for each person | Operator at install, then the application | Operator, once for each batch of roles |
| **First visit works at once** | Yes, if they were named | Yes | No. It waits for the operator | Yes | Yes, while spares last |

In every option the runtime login can act as each role it may use. In (b) and (d) that is fewer roles,
and it protects less.

### 4.2 Removal, reused logins, and the other designs

| | (a) | (b) | (c) | (d) | (e) |
| --- | --- | --- | --- | --- | --- |
| **How removal works, and how fast** | The gate refuses. By a new environment: at the redeploy. By a group: within 60 seconds | As (a). The values last one call | As (a). The role may be retired later | Removing a row acts on the next call, if the gate asks for it | As (a). By the operator's list (5.4): within 60 seconds. The role may be retired later |
| **A reused login** | Refused if the user id is pinned. Today's `people` has no user id | Danger: the new person matches the old one's rows, unless the value is the user id | The request must hold the user id | The row must hold the user id | Refused by the pin. If the operator releases the pin, or puts the new user id on the roster, the new person gets a new role, and none of the old one's `owner` rows |
| **Admission by group (SD-022)** | Only for people already named | Fits | Poor fit: each new member waits | Replaces it | Fits. The role is kept beside the tables, and SD-022's pin does not change |
| **The directory (SD-028, CONTRACT-036)** | It can supply ids for the list | Supplies ids | Supplies ids for a request | Supplies ids for a row | Not needed. It can supply an id for 5.4 |
| **A job asking about a person (#144)** | No change | As SD-022 | A person waiting is `None` | A job could get a full answer | As SD-022 for a group. A full answer for the operator's list |
| **An upgrade of the tables** | No change | The first one is a migration of data | Must check the added roles | No change | Must check the spare and the given roles |

### 4.3 Why not the others

- **(a) alone** needs every future person's name before the tables are installed. It remains right for
  people who are known then.
- **(b)** is the most work and weakens what UMF tables are for. A mistake in one value the host sets
  would show one person another's rows, and the database could not tell. It also needs a UMF release
  first. It would be worth another look if an installation needed more than about a thousand people.
- **(c) alone** makes each new person wait for an operator and a job in the workspace. It has no
  advantage over (e), where the same approval covers many people at once.
- **(d)** has two parts. With shared roles it gives up the database's separation of people, so no.
  As a way to decide who is admitted, with a role for each person still, it can be added on top of (e)
  later (question 2).

## 5. The recommendation

**(e), with (a) kept for the people known at installation.** It is (c) done ahead of time and in bulk.

### 5.1 The operator prepares spare roles

A new mode of `tables-migrate`, run as the identity that installed the tables:

1. `--add-roles 50 --plan` prints the role names it would create and a digest. It changes nothing.
2. `--add-roles 50 --approve <digest>` creates them in one transaction, with the statements that
   installation uses. Each gets the person role, and the login may `SET ROLE` to it. Their names are
   added to the installation's row as `spareRoles`. UMF's own check of the
   roles runs before the commit, so a wrong role leaves nothing behind.

The first run also creates the table of 5.2. If `spareRoles` exists and that table is missing, the command
refuses, and does not create it again. An empty one would make every role look free.

Role names are made from the module's name and a number, for example `<module>_p0007`. They name nobody.
The digest covers the installation it was planned for, so a plan made before another change is refused.

From then on both upgrade paths and the inspection give UMF `people` and `spareRoles` together. All of
them count toward UMF's limit of 1,024.

### 5.2 The host gives one to a new person

A role belongs to one person for good. **A person here is a login and a workspace user id together.** A new
user id for the same login is another person, whoever approved it, and gets another role.

**Where it is recorded.** In a table `batten_tables.role_assignments`, beside the installation's row: role,
subject, user id and the time. The role is the key, and each pair of subject and user id occurs once.

- The operator's identity owns the table. The runtime login may read it and insert into it, and has no
  right to update, delete or empty it. So neither the host nor a fault in it can free a role. On
  PostgreSQL 18 the server refused all three, and a drop, for such a login.
- It is not in the stores schema and not in SD-022's pin. The runtime login can delete rows there, and
  that schema can be provisioned again or pointed elsewhere while the tables stay. Every spare would then
  look free. This table is created, backed up and restored with the tables whose rows hold the role names.
- Releasing a pin, or a roster entry that replaces one, changes nothing in it.

**Who gets which role:**

| The person | Their role |
| --- | --- |
| The pair has a row | The one in the row, always |
| On the roster or the operator's list (5.4), the login is in `people`, and that role has no row yet | The installed role. For the roster the host writes these rows at start, before it serves |
| Anybody else, also when the login is in `people` but its role belongs to another user id | The next spare role |
| Admitted by a group, the login is in `people`, and that role has no row | A spare role. Nobody told the host whose installed role it is |

- Giving a role **creates no role and no grant, and gives the login no right it lacked**. The login may
  already act as every spare role.
- Two instances that admit one person at once end with the same row, because the pair is unique. Two
  people never get one role, because the role is.
- **One required audit row, `identity:role_assigned`**, goes before the insert, with the person as the
  actor and the role's name. If it cannot be written, they get no role and are refused. So the audit may
  name a role that was not given in the end, and never lacks one that was. It covers everybody who
  is given a role, however they were admitted.
- If no spare is left, or the table cannot be read or written, the person is refused. The audit says
  `no_role_available` or `role_unavailable`, and the page gets the same answer as any other refusal.

**The host refuses to start** when the installation has `spareRoles` and the table is missing, or when a
row names a role that is not in `people`, `spareRoles` or `retiredRoles`.

**What this does not cover.** Somebody with the owner's rights can still delete a row. On Lakebase the
platform's superuser role gets every right on a new table (2.5), as it does on the application's records.
No check would find every such change.

**Before the first start with slice 2, the operator checks every login in `people`.** The host knows nothing
of who used an installed role before then. There are two cases:

- **The login is on the roster.** The first start takes the roster as it is. If the login has passed to
  somebody else since the installation, the new person is given the old one's role.
- **The login is off the roster.** Its role gets no row at that start, even if somebody used it earlier. If
  the login is later put on the roster or the operator's list with another user id, the second line of the
  table above gives the new person that role, and with it the old person's rows.

In either case the operator retires the installed role first (5.6), and the new person then gets a spare.
Until slice 5 is built, the operator does not admit such a login.

This also helps a person the operator adds to the roster with a redeploy. Today they pass the gate and
every table call fails.

**When the spares run out.** A spare is used at a person's first visit, and not when they join the group. A
large admitting group can still use them all, and so can anybody who can add people to it. Then:

- new people are refused, and everyone who has a role goes on as before;
- the operator sees a warning in the host's log from the point where fewer than one in five are free, and
  then refusals with `no_role_available` in the audit, at most ten a minute;
- the operator runs `--add-roles` again, and the host uses the new roles within a minute, with no restart.
  Removing people from the group frees nothing, because a role is not given out twice.

### 5.3 What changes inside the host

- UMF's registry is fixed when built, so each spare role is registered from the start, under its own
  name. The host finds the person's role in the assignments first, and from it the key. People in `people`
  keep their subject as the key, so their cursors and retries do not change.
- The host reads the installation again when it finds no free spare, at most once a minute, and builds
  the registry again if roles were added. So new spares need no restart.
- The map from role to subject that an application gets becomes live. It answers for people given a role
  since the start. An unknown role stays unknown, and a spare nobody has shows no name. If a login passed
  to another person, the old role and the new one both answer with that subject. An application that
  shows people by it should show the role or the user id when they differ.
- The connection's `application_name` still carries the person's subject, not the spare's name.

### 5.4 The operator adds one person without a redeploy

`batten-databricks person-add <login> --user-id <id> --roles member`, with the same plan and approval.
It writes a row in the operator's own schema, `batten_tables`, with the login, the user id, the roles and
the time. `person-remove` marks the row and does not delete it, so the list is the record of who was
admitted by it. The login can read the rows and cannot change them.

- The approved environment must allow it, with `access.added: true`. Without that the table is not read.
- The host reads the list at most every 60 seconds. If it cannot, the people on it are refused, and
  people on the roster are not affected.
- The roles must be ones the release declares. The roster wins: an entry there decides for its login,
  and the list can neither change nor remove it.
- `person-remove <login>` takes effect within 60 seconds. On Databricks an open
  stream or a running turn does not ask again today. Slices 3 and 4 of the SD-022 revision make it ask.
  Until they are built, the host refuses to start with `access.added` and agents or `realtime`.
- `context.person` reads the same list, so a job gets a full answer for these people, and
  `unavailable` when the list cannot be read.

### 5.5 An application's administrator adds a person

By adding them to the workspace group that the operator chose as admitting (SD-022). The person's first
visit gives them a role. Batten has no part in changing the group, and the administrator needs the right
to do so in the workspace.

Where that is not possible, the administrator asks the operator, who runs `person-add`. An application
can keep such requests in its own tables. Batten would not act on them.

**An application's code can admit nobody**, whoever is signed in. Otherwise a fault in an application
would be a way past the gate.

### 5.6 Removal, and the end of a role

- Removing the person at the gate is what ends access. The role then does nothing, because only the host
  uses it.
- The assignment stays, so a person who comes back with the same user id gets their role and their records
  back.
- A different user id for the same login gets a new role in every case: after the operator releases the
  pin (SD-022), and also when the operator puts the new user id on the roster or the list, which replaces
  the pin. The old person's `owner` rows and CONTRACT-035 access rows name the old role, so the new person
  matches none of them. **Entitlement rows are different.** They name the login. The operator clears those
  first, before either step, as SD-022 describes.
- `tables-migrate --retire-role <role>`, with an approval, takes away the role's membership of the person
  role, **and the login's right to act as the role**. It moves the name from `people` or `spareRoles` to
  `retiredRoles`. The role is not dropped, its assignment stays, and its name is never used again, because
  stored rows may hold it. It no longer counts toward the limit. If its person comes back they are refused
  with `role_retired`, until the operator gives the role its grants back with `--restore-role`.

### 5.7 Limits

- **Group roles in the database.** A spare role is in none of them. An installation whose row rules name
  a group cannot use spares (5.8).
- **Backstop rows.** CONTRACT-035 rule 6 keeps access rows under a person's role name. They cannot be
  written before the person has a role. For a group that is their first visit. For the operator's list the
  host gives the role when it first reads the entry, within a minute of `person-add`. Until the
  application has written those rows, the person can sign in and may pass the entitlement check, and the
  database still shows them no guarded record. So such an application has to expand its grants for a new
  person when they get a role, for example in a hook on their first visit.
- **The number.** 1,024 people and spares in one installation, less those retired.
- **Rollback.** A host from before this design ignores `spareRoles` and the assignments. The people given a
  spare fail at every table call. A login in `people` gets its installed role again, also when its user id
  has changed since. So an operator who has changed one does not roll back past slice 2. An upgrade of
  the tables by an older batten does not check the spare roles.

### 5.8 An installation that has group roles

**The rule: spares may be used when no row rule of the installed model names a group, and are refused when
one does.** Having group roles is not a reason to refuse. A spare never gets one.

**Why that is safe.** In the database a group role does one thing: it makes a `memberOf` or `memberOfRole`
rule true.

- UMF grants the tables to the shared person role and the batch role, and to no group role.
- With no rule that names a group, the group roles change nothing that is installed. The example
  application's model was compiled with its group rules removed, once with a group role and once without.
  The steps and the expected catalog were identical.
- UMF's rules cannot negate (CONTRACT-035 rule 6). So a missing membership can only hide a row, never
  show one. Even where a rule names a group, a spare leaks nothing.

**Why refuse when a rule does name one.** The person would miss rows that their group should see, with no
error to say why. The example application is such a case: its reviewers see requests through a
`memberOfRole` rule.

**How it is known.** The installation's row holds the whole model, and the host already refuses to start
when its digest differs from the release's own. So nothing is asked of the operator. One function walks
the person rules of every table, through `any`, `all`, `via` and `related`, and looks for the two kinds.
A kind it does not know counts as naming a group. It runs:

1. in `--add-roles`, for the plan and again for the approval;
2. in every table upgrade of an installation that has `spareRoles`, for the plan and for the approval,
   against the **new** model. An upgrade that adds a group rule is refused while there are spares;
3. at the start of a host whose installation has `spareRoles`. This catches an upgrade made by a batten
   that did not know the check.

Each refusal names the table and the rule.

**What a person on a spare cannot do there.**

- They are in no database group. No row of this model depends on that. A right that somebody granted to a
  group role by hand, on something outside the table set, does not reach them.
- They see no record behind a backstop row until the application has written theirs (5.7).
- Their other groups are not affected. On Databricks, entitlement rows for a group and `groupRoles` in the
  environment use the workspace's groups, read with the person's own token, and not the database's.

**Dropping group roles that no rule uses is not the answer.** After installation it is not possible: an
upgrade may change only the tolerated lists of the configuration. Before it, they may still have a use.
On the local host `memberships` is also where entitlements and the directory get a person's groups, and
each group named there must have a group role.

## 6. The check on Lakebase, and the slices

### 6.1 The check on Lakebase, by hand

**It was run, and passed.** This was a check of one sequence of statements on a workspace, not a run of the
feature, which does not exist. It ran on 2026-12-16 on the dev workspace, on a scratch Lakebase project with
PostgreSQL 18.7, with batten at `27d627a1` and UMF 0.10.21. The table set had been installed
in an earlier job. Batten's own code for `tables-prepare` and `tables-migrate` ran there, but with the
admission of the signed release bypassed, so the check says nothing about that step. Slice 1 no longer
waits for the check.

`<person role>` and `<runtime login>` are those of the installation. `<installed role>` is the role of a
person in it who is in no group of `memberships`. As the installing identity, in a later job:

```sql
BEGIN;
CREATE ROLE check_p0001
  NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
GRANT <person role> TO check_p0001 WITH INHERIT TRUE, SET FALSE;
GRANT check_p0001 TO <runtime login> WITH SET TRUE, INHERIT FALSE;
COMMIT;
```

| What was run | Result |
| --- | --- |
| The statements above | They worked, and the transaction committed |
| The six attributes of `check_p0001` in `pg_roles`: login, superuser, bypass of row security, create database, create role, replication | Six times false |
| `SELECT pg_has_role('check_p0001', '<person role>', 'USAGE'), pg_has_role('<runtime login>', 'check_p0001', 'SET'), pg_has_role('<runtime login>', 'check_p0001', 'USAGE')` | true, true, false |
| The rows of `pg_auth_members` that name `check_p0001`, beside those that name `<installed role>` | The same, apart from the role's own name. Both have one row that no statement here asked for: the installing identity is a member with `ADMIN`, without `INHERIT` or `SET`, granted by the platform's superuser. PostgreSQL 16 and later adds it for any creator that is not a superuser, so it is not special to Lakebase |
| As the runtime login: `SET LOCAL ROLE check_p0001`, then `current_user` and a count of a table's rows | `check_p0001`, and 0. The model has no table with an owner rule alone, so the table shows a row to its owner or a reviewer. It held other people's rows, so they were hidden |
| UMF's `inspect_table_history`, with `check_p0001` added to the person roles | Passed, with the same head digest as before |
| Batten's table host, started again | It started, and an installed person wrote and read. It ran in a job as the app's login, and no App was deployed |
| `REVOKE check_p0001 FROM <runtime login>` and `REVOKE <person role> FROM check_p0001`. Then `SET ROLE check_p0001` as the login | Both worked. Then refused with `42501` |

**Two limits:**

- **The installing identity had many rights.** It had created the project, so it had `CREATEROLE` and
  `BYPASSRLS` and was a member of the platform's superuser role. A weaker one was not tried there, and
  neither was one other than the identity that installed the tables. An earlier run by hand on local
  PostgreSQL 18, which is not a test in this repository, gave the same results for the statements, the
  roles and the `REVOKE`s with an identity that had only `CREATEROLE`.
- **No host was running while the role was added.** Each check started a new one. Slice 2 needs a running
  host to notice new roles (5.3), so its test and the run in slice 6 must show that.

**The fallback is not needed for that identity.** If Lakebase refuses a weaker one, it is option (a) with
roles that name nobody. The operator prepares all the spare roles in the installation itself. Sections 5.2
to 5.8 and slices 2 to 5 stay as they are. What is lost is `--add-roles`: the number is fixed at
installation, an existing installation gets none without being installed again, and when the spares run
out the only answer is a new installation.

### 6.2 The slices

None needs a UMF release. Each says what it needs from UMF.

1. **Spare roles.** `tables-migrate --add-roles`, `spareRoles`, the assignments table, both upgrade paths
   and the inspection.
   From UMF: the existing role check. Tests on local PostgreSQL: a plan changes nothing; a stale digest
   is refused; the head does not change; an upgrade checks the spares, and refuses one that was given a
   further right; the login cannot write the installation, and can
   insert an assignment but not update, delete or empty them; an installation with group roles that no rule
   names gets spares; one with a group rule is refused, also when the rule is nested; an upgrade that adds
   a group rule is refused while there are spares, and so is the start of a host after one.
2. **A role for an admitted person.** The assignment, its audit row, the registry and the live map. It
   is useful alone, for a roster person added by a redeploy. From UMF: nothing. Tests: two people
   admitted at once get two roles, and each reads only their own rows; two instances give one person one
   role; none left is refused; a retry and a cursor still work after a restart; a person in `people`
   keeps their outcomes; new spares are used without a restart; no audit row, no role; a roster entry
   with a new user id gets a new role and reads none of the old person's rows, for an installed role and
   for a spare; the same after the stores schema is emptied and provisioned again; a missing table, or a
   row with an unknown role, refuses the start.
3. **Admission by group with tables.** It removes SD-022's refusal. It needs slices 1 and 2 of the SD-022
   revision. From UMF: nothing. Tests: a person in an admitting group reads their rows on a first visit;
   they are refused after leaving it; another user id with the same login is refused, and gets another
   role after a release.
4. **The operator's list.** `person-add`, `person-remove`, `access.added` and `context.person`. It needs
   slice 2, and not SD-022's admission. From UMF: nothing. Tests: added and removed within the window; a
   list that cannot be read refuses those people only; the roster wins.
5. **Retiring a role, and restoring it.** From UMF: the existing role check. Tests: the login can no longer
   act as a retired role; its person is refused; after a restore they read their own rows again.
6. **A workspace run** of slices 1 to 4, with `--add-roles` as the operator's job and then a person's first
   visit.

Contracts change with the slice that builds each part: CONTRACT-001 (who is admitted), CONTRACT-021 (a
job's answer) and CONTRACT-035 (when a backstop row can be written).

## 7. Questions for the owner

1. **Is a pool of spare roles acceptable?** Recommended: yes. The operator approves a number of people
   and not each one by name. Who they are is decided by the roster, the group or the operator's list. Each
   role that is given has an audit row, whoever gets it. An admission by a group has a row of its own
   (SD-022). For the roster the record is the approved environment, and for the list it is the list.
2. **Should an administrator be able to admit a person from inside the application, with a row such as an
   entitlement?** Recommended: not now. It makes the application's own code part of the gate. A group or
   the operator's list covers both needs. If it is wanted later, it can use the same spare roles.
3. **How many spare roles, and when to warn?** Recommended: the operator chooses, with no default, and
   the host warns when fewer than one in five are free. How long UMF's check takes with a thousand roles
   is not known. On Lakebase it took 2.8 seconds for 52. Slice 1 should measure it.
4. **May an installation with group roles use spares?** Recommended: yes, when no row rule names a group,
   and no otherwise (5.8). The check needs nothing from the operator. The cost is that an application with
   spares cannot add a group rule later. If one needs both, a later slice could let the operator prepare
   spares for one named group role. That should wait until an application asks.
5. **Should the operator's list be off unless the environment allows it?** Recommended: yes. The approved
   environment is today the whole record of who is admitted. An operator should have to say that it no
   longer is.
6. **May an application's administrator manage the admitting group?** Recommended: yes, for a group made for
   this application alone, which gives nothing else in the workspace. Then the administrator can decide
   who uses the application and nothing more. Whether the workspace lets someone manage one group and no
   other is not known, and its owner has to say. If it does not, only the operator adds people, through
   5.4, and slice 4 comes before slice 3.
7. **Should UMF get a rule that reads an identity the host sets, for option (b)?** Recommended: no. Ask
   again only if an installation nears the limit of 1,024.
