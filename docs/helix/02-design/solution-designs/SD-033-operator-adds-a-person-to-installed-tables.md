---
ddx:
  id: SD-033
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: SD-028
      kind: informed_by
    - id: SD-031
      kind: informed_by
    - id: batten.databricks-remaining-work
      kind: informed_by
---

# SD-033: The operator adds one person to an installed UMF table set

**Status**: Proposed. [#204](https://github.com/DocumentDrivenDX/batten/pull/204) builds it. It follows the owner's decision of 2026-12-18, recorded in
[SD-022](SD-022-a-persons-groups-on-the-databricks-host.md): for now the operator adds a person to an
application with UMF tables with one small command, and a group admits only people the operator has
added. One shared database role with a signed person was paused, and was resumed on 2026-12-21 for
installations that choose it ([SD-034](SD-034-a-person-added-while-the-host-runs.md)); this command stays
for per-person installations. Spare roles
([SD-031](SD-031-people-added-after-a-table-install.md)) are rejected. Batten is read at `9b357310`, and UMF
at the pinned `umf-v0.10.21`. It covers the UMF-tables part of R11 in the
[remaining-work record](../databricks-remaining-work.md).

## 1. The question

A UMF table set gives each person a PostgreSQL role of their own. The roles are made when the tables
are installed, and nothing adds one later. So a person the operator names after installation passes
the gate and fails at every table call, and a workspace group cannot admit anybody to a deployment that
serves UMF tables (SD-022 refuses the start).

This design adds one named person to an installed table set, with no new installation and no new code
deployed, and lets a group admit exactly the people added that way.

## 2. What exists today

Paths under `umf_postgres/` and `hosting/` are in `packages/batten-local/src/batten/`.

- **Batten makes the roles, not UMF.** `provision_table_roles` (`umf_postgres/local/provision.py:42`)
  creates each person's role with no login and no special right, grants it the shared person role with
  `INHERIT TRUE, SET FALSE`, and grants it the group roles that `memberships` names. `store`
  (`umf_postgres/local/_prepared_tables.py:105`) lets the runtime login `SET ROLE` to each person's role
  with `INHERIT FALSE`, and writes the people with the bundle into the one row
  `batten_tables.installation`, which the login can only read.
- **UMF checks the roles it is given.** Every install, upgrade and inspection passes the people's roles
  as `person_roles`. `inspect_table_history` and `verify_native_role_scope`
  (`umf_access/lifecycle/roles.py`) check that each one inherits the person role, reaches neither the
  owner nor the batch role, has no special right and administers no role, and that there are at most
  1,024. The installed state UMF compares lists the configured roles and not the people, so one more
  person changes no digest and needs no migration (SD-031, 2.4).
- **Upgrades keep the list.** Both upgrade paths read `people` from the installation row and pass it to
  UMF (`umf_postgres/local/_prepared_tables.py:336`, `umf_postgres/local/tables.py:156`, `:219`). A person added
  to that row is therefore checked by every later upgrade. **But neither upgrade path takes a lock**: each
  reads the row and later writes it back, so an add that commits in between would be lost from `people`
  while its role and record stay. Both take the install's lock now (3.7).
- **The host reads the list once, at start** (`umf_postgres/hosted_tables.py:121`) and builds UMF's
  session registry from it. The registry is fixed when built: an unknown subject is refused with
  "subject has no grant for this session kind" (`umf_access/unified/session_policy.py:81`).
- **A request becomes a role through its subject**, `user:<login>` (`umf_postgres/__init__.py:147`).
- **The gate's group path** (`hosting/databricks/identity.py`, `_fits` and `_enter`) admits somebody off
  the roster when `Me` puts them in an admitting group, pins the login to their workspace user id, and
  writes `identity:admitted`. `check_admission` (`hosting/databricks/_admission.py:23`) refuses the
  start where the deployment has no prepared worker, which includes every deployment with UMF tables.

**What UMF already provides here, and what it does not.** UMF provides the check of a role set,
before and after any change, and accepts a person role it was not given at installation. It does not
create roles or grants, at installation or later. So the command reuses the statements batten already
runs at installation and UMF's existing check. **UMF needs no change for this design.**

A hand-written test outside this repository made the same statements after installation on local
PostgreSQL 18, as a less privileged installer, with and without a group role. The person read and wrote
the right rows after a restart of the host, and was refused before it. A table upgrade then passed with
the person included.

## 3. The command

```sh
batten-databricks tables-migrate BUNDLE DEPLOYMENT --login RUNTIME_LOGIN \
  --add-person LOGIN --user-id WORKSPACE_USER_ID [--group NAME ...]
```

A new mode of `tables-migrate`, beside `--grant-batch`, and like it run alone. It admits the release and
the environment as every `tables-migrate` does, connects as the provisioning identity, and does
everything in **one transaction**:

1. Take the lock that the prepared install takes, and that both upgrade paths now take too (3.7).
2. Read the installation row, inside the lock. Refuse, with no change, for any reason in 3.2.
3. If the person is already added with the same user id, role and groups, print `unchanged` and stop.
   Nothing is written, not even the table of 3.3 or an audit row. `unchanged` says the records agree; it
   does not grant again what an operator revoked by hand (section 7). If the record and the role are
   there but the login is missing from `people`, the half state of 3.7, the same arguments put it back:
   steps 5 to 7 and 9 run, no role or row is created, and the status is `repaired`.
4. `CREATE ROLE <role> NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION`.
5. `GRANT <person role> TO <role> WITH INHERIT TRUE, SET FALSE`, and each `--group`'s database role the
   same way.
6. `GRANT <role> TO <runtime login> WITH SET TRUE, INHERIT FALSE`.
7. Add `subject → role` to `people` in the installation row.
8. Insert the audit row (3.3).
9. Run UMF's `inspect_table_history` as the owner role, with every person role including the new one,
   against the installed bundle. A refusal undoes the whole transaction.

It prints one line of JSON: `{"status": "added" | "unchanged" | "repaired", "subject", "role", "groups"}`. Its refusals
print `tables-migrate refused: <reason>` and leave with status 2, as the other modes do. The text names
no other person's role.

Steps 4 to 6 are the statements of `provision_table_roles` and `store`, moved into one shared function
that installation keeps calling, so there is one way to make a person's role.

### 3.1 Who runs it, and as which identity

- **The operator**, as the **provisioning identity**: the identity that installed the tables. It
  created the person role and the group roles, so it administers them and may grant them. PostgreSQL 16
  and later gives a creator without `SUPERUSER` the `ADMIN` option on each role it creates. Another
  identity that can create roles but did not install is refused when it grants the person role (seen
  on local PostgreSQL 18 in the test of section 2).
- **On Databricks** the database can be reached only from inside the workspace, so it runs as a job
  there, as `tables-migrate` does today.
- **The running application never holds this right.** Its runtime login has no `CREATEROLE` and no
  `ADMIN` option on any table role. The command checks this before it commits: if the runtime login is a
  superuser, can create roles, or administers any table role (owner, person, batch, a group role or a
  person's own role), it refuses (`runtime_login_too_strong`). `ADMIN` on a group role would let it hand
  that group to a role it acts as, and so reach that group's rows. UMF's role check already refuses a
  person role that administers a role.
- **`--login` must be the runtime login of these tables**, because step 6 grants it the new role. A
  prepared install records it (`installationSettings.runtimeRole`), and `--login` must be that one. An
  installation made from source does not record it; there the login must still be able to act as at
  least one installed person's role, which the installation granted it for every person. Not all of
  them, because the operator may have revoked some (section 7). Otherwise `not_runtime_login`.
- **An installation whose roles were adopted** (`--adopt-roles`) was made by an identity that may not
  create roles. The command does not adopt a role the operator made elsewhere: it creates the role, and
  where the identity may not create or grant it, it refuses as `not_permitted`, with no change. Adding
  people there means running it as an identity that may, or installing again.

### 3.2 What is known, and what is refused

A person is **known** when the approved environment of the deployment the command admits would let
them in, by one of two routes:

- **The roster.** The login is in `access.use`, and the workspace user id of its identity binding is
  `--user-id`.
- **An admitting group.** The environment marks at least one entry of `groupRoles` with `"admit": true`,
  and the login is not on the roster. The command cannot read another person's groups. The gate checks
  the group at every sign-in, and a person who is added and in no admitting group is refused there
  (section 5).

Refusals, each with no change:

| Condition | Reason |
| --- | --- |
| The login is not `<name>@<domain>`, or the user id is not 1 to 20 digits | `malformed` |
| Neither route above lets the person in | `not_admissible` |
| On the roster with another user id | `not_admissible` |
| A `--group` that the UMF configuration's `groupRoles` does not name | `unknown_group` |
| The login is in `people` already, under another role, user id or set of groups. This includes the people installed with the tables | `collision` |
| The user id was added under another login | `collision` |
| A role with the new role's name exists, and is not this person's | `collision` |
| The installation already has 1,024 people | `limit` |
| The tables are not installed | as `tables-migrate` today |
| `--login` is not the runtime login a prepared install recorded, or, where none is recorded, may act as none of the installed people's roles | `not_runtime_login` |
| The runtime login is a superuser, can create roles or administers any table role | `runtime_login_too_strong` |
| This identity may not create the role or grant it, for example where the roles were adopted | `not_permitted` |
| UMF's check refuses | UMF's code, for example `role-scope-mismatch` |

### 3.3 The audit row

A table `batten_tables.people_added`, beside the installation row, created by the first add:

| Column | Holds |
| --- | --- |
| `subject` | `user:<login>`, unique |
| `user_id` | the workspace user id, unique |
| `role` | the role's name, unique |
| `groups` | the UMF group names, sorted |
| `added_at` | the database's time |
| `added_by` | `session_user`, the provisioning identity; not the owner role the transaction switches to for UMF's check |

The provisioning identity owns it. The runtime login may only read it. The row is written in the same
transaction as the role, so there is never a role without its row, or a row without its role. It is
the record of who added whom and when, and it carries the user id that the gate compares (section 5).
It is not in the stores schema, because that schema may be provisioned again or pointed elsewhere while
the tables, whose rows name the role, stay.

### 3.4 How the person is named

The role is `<module>_u<user id>`, for example `approval_u1234567890123456`: the UMF configuration's
`module` and the workspace user id, never the login. The name must fit PostgreSQL's 63 bytes; a module
name that leaves no room is refused as `malformed`.

- A login that passes to another person comes with another user id. Its new role would have another
  name, and an `owner` rule compares the stored role name, so the new person would match none of the old
  person's rows.
- But `people` is keyed by login, and the host maps a request's `user:<login>` to a role through it. So
  the role name alone does not keep a new person on a reused login from the old role. Three checks do:
  - the command refuses the login once added (`collision`), since removing a person is out of scope
    (section 7);
  - on the group path, the gate compares the person's user id with the one recorded (section 5), and
    SD-022's pin does too;
  - **on the roster path**, the host does not start when the roster gives an added login another workspace
    user id than its `people_added` row. The roster is the only record of who a roster person is, and
    the gate trusts it, so this is checked at start, for every path at once: header mode, `token` mode and
    jobs. It is one comparison of two maps the host holds at start.
- The two people installed with the first deployment keep the role names they were installed with. Their
  user id is not recorded, so the roster check cannot cover them. A login of theirs that passes to
  somebody else would reach their rows, as it would today (question 3).
- The two people installed with the first deployment keep the role names they were installed with.

### 3.5 Group roles

Where the release has row rules by group (`memberOf`, `memberOfRole`), a person sees those rows only
through a database group role. `--group NAME` grants the role that the UMF configuration's `groupRoles`
gives `NAME`, as `memberships` does at installation.

- The operator chooses the groups. Batten does not derive them from workspace groups: the workspace
  groups decide who may enter and which declared roles they get, the database groups decide rows, and
  only the operator maps one to the other (as at installation).
- A second run with other groups is refused as `collision`. Changing a person's database groups later
  is out of scope.

### 3.6 The limit

UMF checks at most 1,024 person roles. The command counts `people` before it creates anything and
refuses the 1,025th as `limit`. An installation near the limit is the point to reconsider the shared role
the owner paused.

### 3.7 One change of the table set at a time

An install, an upgrade and an add each read the installation row and write it back. All of them take
the same transaction-scoped advisory lock first, and read the row after it, in the same transaction:
the prepared install as today, the add (step 1), and **both upgrade paths**, which take none today. The
source upgrade also moves its read into its transaction. So an add waits for an upgrade, or the other
way round, and neither writes back a row the other changed.

**If a half state is ever found** (a `people_added` row and its role, and the login not in `people`, for
example from an upgrade by a batten without the lock), the host's gate ignores that row, so a group
admits nobody on it, and `--add-person` with the same arguments repairs it (step 3). Any other mix is
refused as `collision`.

**A replayed prepared install** (`--install` with `--expected-replay-head`, for an install whose reply
was lost) compares the installation's people with those it was given, so after an add it is refused as
"prepared installation differs from the committed head". That is right: the install it would replay is
done, and an add came after it.

## 4. How the running host learns of the person

**By a restart of the host.** The host reads `people` and `people_added` once, at start, as it reads the
installation today. No code is deployed, the bundle and the environment do not change, and nothing new
runs inside the host.

- On Databricks: stop and start the App. Whether a start alone serves the active deployment again was
  not checked on a workspace. If it does not, deploying the same source again is the fallback; that is
  still not a new release.
- **Before the restart** a person admitted by a group and added since the start is refused with the
  uniform `403`, and the audit says `not_added`. A roster person added since the start is let in and gets
  `unavailable` at each table call, as today.
- **After the restart** both read and write their own rows.

A re-read inside a running host (rebuild UMF's registry when an unknown added person arrives, at most
once a minute) would spare the restart. It is more code in the host's hottest path, and adding people is
rare. Question 1.

## 5. Admission by group with UMF tables

SD-022's refusal at start is lifted **only in this form: admitted by a group, and added by the
operator.**

- `check_admission` no longer refuses a deployment that serves UMF tables. Its other conditions stay:
  `token` verification and `audit` and `identity` in the stores binding (agents are allowed since
  #198, and realtime since #205).
- At start the host gives the gate the added people: `subject → user id` from `people_added`, for logins
  that are also in `people`. An installation without that table gives an empty map.
- At start, a roster login with a `people_added` row whose user id is not the roster's refuses the start
  (3.4).
- In the group path, after `Me` has put the person in an admitting group and before the pin:
  - the subject has no row in `people_added`: refused, reason `not_added`;
  - the row's user id is not the person's: refused, reason `mismatch`.
- The answer is the same uniform `403` as every other refusal. The reason goes to the audit record only,
  at most ten times a minute each, as SD-022 3.7 says. `identity:admitted` is written as today.
- Somebody added and later removed from the admitting group is refused as `no_admitting_group`, within
  60 seconds, as today.
- Otherwise the roster path does not change. A roster person needs no `people_added` row.
- A person installed with the tables, off the roster and in an admitting group, has no row, so a group
  does not admit them. They stay on the roster. Question 3.

**Nothing changes for existing installations**, with or without UMF tables: no table is created and no
row is read until the operator adds somebody, a deployment without `admit` takes the same path as
before, and a deployment with a prepared worker (#193) admits by group without naming anyone, as before.

## 6. The two hosts

- **The Databricks host, on Lakebase.** The statements were checked by hand on 2026-12-16 (SD-031, 6.1):
  they worked, a host started afterwards served an installed person, and UMF's check passed with the new
  role. **Not checked there:** an installing identity weaker than the project's creator, which had
  `CREATEROLE`, `BYPASSRLS` and the platform's superuser role; an identity other than the installer; the
  `people_added` table, on which Lakebase's event triggers will grant the platform's roles rights as on
  the installation row (they are not in UMF's schema, so UMF's privilege check does not see them); a
  person added later signing in to an App; a group role; and whether starting the App again needs a
  deploy. Slice 3 is the workspace run.
- **A hosted PostgreSQL 18 outside Databricks** (the standalone and embedded hosts on a local server)
  uses the same command and the same code. The tests run there, with Lakebase imitated.
- **The local development host** keeps its installation in `deployment.json` in its data directory, and
  its people are development identities fixed at `init`. It is out of scope: a new person there is a new
  data directory, as today.

## 7. Removing a person

Out of scope. What the operator does today, and still does:

- Take the person off the roster, or out of the admitting group. The gate then refuses them (a group:
  within 60 seconds). The role does nothing by itself, because only the host uses it.
- Leave the role and its `people_added` row. The role is never dropped or given to anybody else, because
  stored rows name it, and a person who comes back with the same user id gets their rows back.
- To be sure the host cannot use it, as the provisioning identity: `REVOKE <role> FROM <runtime login>`,
  and restart the host. That person is then refused at every table call. The role stays in `people`, and
  UMF keeps checking it.

  After that revoke, `--add-person` with the same arguments still prints `unchanged` and does not grant
  again: `unchanged` means the records agree, not that the host may use the role. Adding other people
  still works.

**A mistyped login.** The gate compares the forwarded email exactly, with no case folding, so logins
that differ only in case are two people to the command. They share no rows, since each role is named
from its user id. The command cannot check a login that is on no roster. A wrong login then holds the
user id, and the corrected login is refused as `collision`. Nobody can sign in with the wrong login, so its role names no row. The repair, by hand, as
the provisioning identity, in one transaction: take the lock of 3.7; `REVOKE <role> FROM <runtime
login>`; delete the row from `people_added`; remove the login from `people` in the installation row;
`DROP ROLE <role>`. Then add the right login. Only for a role that no row names.

A later `--retire-person`, which does that revoke, moves the role out of `people` and frees the login for
a new person, can follow when it is needed.

## 8. Questions for the owner

1. **Restart, or re-read in the running host?** Recommended: restart. Adding a person is rare and done by
   the operator, who can restart the App in the same job. A re-read can come later without changing the
   command.
2. **Does the command need a plan and an approved digest, like an upgrade?** Recommended: no. It changes
   one named person, and its inputs, the login, the user id and the groups, are what the operator
   approves. It changes nothing when run again, and refuses everything else.
3. **May a person installed with the tables be admitted by a group?** Recommended: not now. Their user id
   is not recorded, so nothing ties their role to one person, on the roster either (3.4). They stay on
   the roster. If it is wanted, `--add-person` can record the user id for an installed login whose role
   exists, without creating one; that would also bring them under the roster check at start.
4. **Should the command check the person's workspace group?** Recommended: no. Only the person's own
   token can read their groups, and the gate checks them at every sign-in. Adding somebody who is in no
   admitting group lets nobody in.
5. **Should UMF change for this?** Recommended: no, and nothing here asks it to. If adding people often
   needs no restart (question 1), a UMF session registry that can grow would help; batten can rebuild
   its own instead, so even that is not a UMF change.

## 9. Slices

1. **The command.** The shared role function, `--add-person`, `people_added` and UMF's check. Tests on
   local PostgreSQL 18 with Lakebase imitated: a person added later reads and writes the right rows after
   a restart, and with a group sees the group's rows; a second run changes nothing and says so; unknown,
   malformed, duplicate and colliding names are refused and change nothing; the audit row is written
   with the role; the runtime login cannot create roles or grant the person role; an upgrade after an add
   passes and keeps the person; an upgrade of either path that overlaps an add keeps the person; a half
   state is repaired by the same arguments, and the gate ignores its record meanwhile; a refusal by UMF's
   check undoes everything; a runtime login that is a superuser or administers a group role is refused;
   after a person's role is revoked from the runtime login, the same arguments print `unchanged` and
   another person can still be added; an installation with nobody added behaves as before.
2. **Admission by group with UMF tables.** The lifted refusal and `not_added`. Tests: a person in an
   admitting group who was added reads their rows after a restart; one who was not added is refused with
   the uniform `403` and `not_added` in the audit, also before the restart; another user id for an added
   login is refused as `mismatch`; a host whose roster gives an added login another user id does not
   start; a deployment with a prepared worker and a roster deployment behave as before.
3. **A workspace run** on Lakebase: install with two people, add a third as a job, restart the App, and
   the third signs in. It answers what section 6 lists as not checked. It needs the owner's word to run.

Slices 1 and 2 ship together, because slice 2 without slice 1 admits nobody and slice 1 alone gives a
group nothing.

## 10. Contract text (proposed; not applied in this pull request)

### CONTRACT-001, "Group claims on Databricks", rule 7 changed and rule 9 added

> 7. The start is refused without `token` verification, without `audit` and `identity` in the stores
>    binding (so the row of 6 outlives the App's own disk), with `"admit"` other than `true`, and for a
>    release that declares `realtime`, whose channels do not ask again yet.

Rule 8 (slice 3 of SD-022, #198) stays. Then:

> 9. Where the deployment serves UMF tables, a group admits only a person the operator has added with
>    `tables-migrate --add-person`, under the workspace user id the person signs in with. Anybody else
>    in an admitting group is refused with the uniform `403`: `not_added` when the login was not added,
>    `mismatch` when it was added with another user id. The host learns of a person added after its start
>    when it starts again. Nobody is created from group membership. On any path, a host does not start
>    when the roster gives a login the operator added another workspace user id.

### The hosting guide, "Let a workspace group decide who may enter"

Replace "A deployment that serves UMF tables is refused too: each person needs a database role of their
own there." with:

> With UMF tables a group admits only the people you have added with `tables-migrate --add-person`, and
> the host learns of them when it starts again. Somebody in the group whom you have not added is refused.
