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

**Status**: Proposed. Nothing in it is built. It answers the question SD-022 leaves open. The
revision of SD-022 is on the branch `easel/item20-sd022-group-admission-revision` and follows
[#155](https://github.com/DocumentDrivenDX/batten/pull/155). Batten is read at `27d627a1`, and UMF at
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
When a new person is admitted, the host gives them the next spare role and never gives that role to
anybody else. Nothing that runs for a person creates a role or a grant. UMF needs no change.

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
  should add nothing to those lists. No run has shown that.
- The rehearsals installed UMF tables with person roles there. They are not a recorded run. Creating
  another role later, as the same identity, uses the same statements. It has not been tried.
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
| **Who did what, in the database** | As today | Only the group, unless UMF records the value | As today | Only a shared role | As today. The role's person is in the host's row |
| **UMF's checks** | All kept | Must be designed again | All kept | Pass, but protect less | All kept |
| **Deny by default** | Yes | Only if a missing value denies | Yes | Yes, in the host | Yes. With no spare role, refused |
| **Works on Lakebase** | As install does | Not known | Not tried. It uses install's statements | Probably, not tried | Not tried. It uses install's statements |
| **Who acts** | Operator, at install | Operator at install, then nobody | Operator, once for each person | Operator at install, then the application | Operator, once for each batch of roles |
| **First visit works at once** | Yes, if they were named | Yes | No. It waits for the operator | Yes | Yes, while spares last |

In every option the runtime login can act as each role it may use. In (b) and (d) that is fewer roles,
and it protects less.

### 4.2 Removal, reused logins, and the other designs

| | (a) | (b) | (c) | (d) | (e) |
| --- | --- | --- | --- | --- | --- |
| **How removal works, and how fast** | The gate refuses. By a new environment: at the redeploy. By a group: within 60 seconds | As (a). The values last one call | As (a). The role may be retired later | Removing a row acts on the next call, if the gate asks for it | As (a). By the operator's list (5.4): within 60 seconds. The role may be retired later |
| **A reused login** | Refused if the user id is pinned. Today's `people` has no user id | Danger: the new person matches the old one's rows, unless the value is the user id | The request must hold the user id | The row must hold the user id | Refused by the pin. If the operator releases the pin, the new person gets a new role, and none of the old one's `owner` rows |
| **Admission by group (SD-022)** | Only for people already named | Fits | Poor fit: each new member waits | Replaces it | Fits. The pin of SD-022 gets one more column |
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
   added to the installation's row as `spareRoles`. UMF's own check of the roles runs before the
   commit, so a wrong role leaves nothing behind.

Role names are made from the module's name and a number, for example `<module>_p0007`. They name nobody.
The digest covers the installation it was planned for, so a plan made before another change is refused.

From then on both upgrade paths and the inspection give UMF `people` and `spareRoles` together. All of
them count toward UMF's limit of 1,024.

### 5.2 The host gives one to a new person

A person who passes the gate and has no role in `people` is given one spare role, on their first visit.

- It is one row in the stores schema: application, subject, workspace user id, role, and when they were
  first and last admitted. For people admitted by a group, this is the pin SD-022 already needs, with
  the role added.
- The row is written by the runtime login. **It creates no role and no grant, and gives the login no
  right it lacked**: the login may already act as every spare role.
- A role can be in one row only, and the database enforces that. Two instances that admit the same
  person at once get the same row.
- If no spare is left, or the row cannot be read or written, the person is refused. The audit says
  `no_role_available` or `pin_unavailable`, and the page gets the same answer as any other refusal.
- The host warns in its log when few are left. It never creates one.
- A host that uses spare roles needs a stores binding, and is refused at start without one.

This also helps a person the operator adds to the roster with a redeploy. Today they pass the gate and
every table call fails.

### 5.3 What changes inside the host

- UMF's registry is fixed when built, so each spare role is registered from the start, under its own
  name. A person who has been given one is looked up in the host's row first. People in `people` keep
  their subject as the key, so their cursors and retries do not change.
- The host reads the installation again when it finds no free spare, at most once a minute, and builds
  the registry again if roles were added. So new spares need no restart.
- The map from role to subject that an application gets becomes live. It answers for people given a role
  since the start. An unknown role stays unknown, and a spare nobody has shows no name.
- The connection's `application_name` still carries the person's subject, not the spare's name.

### 5.4 The operator adds one person without a redeploy

`batten-databricks person-add <login> --user-id <id> --roles member`, with the same plan and approval.
It writes a row in the operator's own schema, `batten_tables`. The login can read the row and cannot
change it.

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
- The row stays, so a person who comes back with the same user id gets their role and their records
  back.
- A different user id for the same login is refused. The operator first clears what the old person held,
  then releases the pin, as SD-022 describes. There the release deletes the row. With tables it must
  keep the role and drop only the claim on the login, so that the role is never given out again. The new
  person gets a new role.
- `tables-migrate --retire-role <role>`, with an approval, takes the role's grants away and moves its
  name to `retiredRoles`. It is not dropped, and its name is never used again, because stored rows may
  hold it. A retired role no longer counts toward the limit. If its person comes back they get a new role,
  and no longer own their old rows, so an operator retires only the roles of people who will not.

### 5.7 Limits

- **Group roles in the database.** A spare role is in none of them. An installation whose row rules name
  a group cannot use spares (5.8).
- **Backstop rows.** CONTRACT-035 rule 6 keeps access rows under a person's role name. They cannot be
  written before the person has a role. For a group that is their first visit. For the operator's list the
  host gives the role when it first reads the entry, within a minute of `person-add`. Until the
  application has written those rows, the person can sign in and may pass the entitlement check, and the
  database still shows them no guarded record. So such an application has to expand its grants for a new
  person when they get a role, for example in a hook on their first visit.
- **Names given at installation.** `people` holds no user id. If a login there never signed in and passes
  to somebody else, who is then admitted by a group, that person gets the installed role. Any other
  login is pinned by its first visit or by the roster.
- **The number.** 1,024 people and spares in one installation, less those retired.
- **Rollback.** A host from before this design ignores `spareRoles`, so the people given one fail at
  every table call. An upgrade run by an older batten does not check those roles.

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

## 6. Slices

None needs a UMF release. Each says what it needs from UMF.

1. **Spare roles.** `tables-migrate --add-roles`, `spareRoles`, both upgrade paths and the inspection.
   From UMF: the existing role check. Tests on local PostgreSQL: a plan changes nothing; a stale digest
   is refused; the head does not change; an upgrade checks the spares, and refuses one that was given a
   further right; the login cannot write the installation; an installation with group roles that no rule
   names gets spares; one with a group rule is refused, also when the rule is nested; an upgrade that adds
   a group rule is refused while there are spares, and so is the start of a host after one.
2. **A role for an admitted person.** The row, the registry and the live map. It is useful alone, for a
   roster person added by a redeploy. From UMF: nothing. Tests: two people admitted at once get two
   roles, and each reads only their own rows; two instances give one person one role; none left is
   refused; a retry and a cursor still work after a restart; a person in `people` keeps their outcomes;
   new spares are used without a restart.
3. **Admission by group with tables.** It removes SD-022's refusal. It needs slices 1 and 2 of the SD-022
   revision. From UMF: nothing. Tests: a person in an admitting group reads their rows on a first visit;
   they are refused after leaving it; another user id with the same login is refused, and gets another
   role after a release.
4. **The operator's list.** `person-add`, `person-remove`, `access.added` and `context.person`. It needs
   slice 2, and not SD-022's admission. From UMF: nothing. Tests: added and removed within the window; a
   list that cannot be read refuses those people only; the roster wins.
5. **Retiring a role.** From UMF: the existing role check.
6. **A workspace run** of slices 1 to 4: roles added after installation as the operator's job on
   Lakebase, then a person's first visit.

**Try the first step of 6 early.** Whether Lakebase lets the installing identity add a role later is the
one fact that could change this design. It needs a test database and slice 1 only.

Contracts change with the slice that builds each part: CONTRACT-001 (who is admitted), CONTRACT-021 (a
job's answer) and CONTRACT-035 (when a backstop row can be written).

## 7. Questions for the owner

1. **Is a pool of spare roles acceptable?** Recommended: yes. The operator approves a number of people
   and not each one by name. Who they are is decided by the group or by the operator's list, and each
   admission is recorded.
2. **Should an administrator be able to admit a person from inside the application, with a row such as an
   entitlement?** Recommended: not now. It makes the application's own code part of the gate. A group or
   the operator's list covers both needs. If it is wanted later, it can use the same spare roles.
3. **How many spare roles, and when to warn?** Recommended: the operator chooses, with no default, and
   the host warns when fewer than one in five are free. How long UMF's check takes with a thousand roles
   is not known. Slice 1 should measure it.
4. **May an installation with group roles use spares?** Recommended: yes, when no row rule names a group,
   and no otherwise (5.8). The check needs nothing from the operator. The cost is that an application with
   spares cannot add a group rule later. If one needs both, a later slice could let the operator prepare
   spares for one named group role. That should wait until an application asks.
5. **Should the operator's list be off unless the environment allows it?** Recommended: yes. The approved
   environment is today the whole record of who is admitted. An operator should have to say that it no
   longer is.
6. **May an application's administrator manage the admitting group?** This is for the workspace's
   owner, and is not known. If not, only the operator can add people, through 5.4, and slice 4 should
   come before slice 3.
7. **Should UMF get a rule that reads an identity the host sets, for option (b)?** Recommended: no. Ask
   again only if an installation nears the limit of 1,024.
