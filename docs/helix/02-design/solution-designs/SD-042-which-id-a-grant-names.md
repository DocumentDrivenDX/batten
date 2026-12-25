---
ddx:
  id: SD-042
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-035
      kind: informed_by
    - id: CONTRACT-036
      kind: informed_by
    - id: SD-034
      kind: informed_by
    - id: SD-035
      kind: informed_by
---

# SD-042: Which id a person's grant names

**Status**: Proposed. Nothing is built. The owner decides the question in section 10. Until then the rule
of section 2 stands. The record is read at main `780d1666`, with
[#319](https://github.com/DocumentDrivenDX/batten/pull/319) (`OperationCall.person_id`, at `dcaf24a0`),
and the drafts SD-039 (#305, `790e95bc`) and SD-040 (#303, `ee41a6bf`).

## 1. The question

A CONTRACT-035 grant row names a person in its `subject` column. Batten compares that column with a
value it takes from the caller. Today that value is the sign-in subject for most people and the
permanent person id for people that only an invitation admits. Once #319 merges, an application's code
can read the caller's permanent id from `call.person_id`. An application that writes grants then has to
know which of the two values to store. It also has to know what happens to grants after an operator
links a second sign-in to an earlier person (SD-039 3.10).

This record asks whether batten should compare a person's grants with their permanent id on every host
and every profile, what that costs the applications that write grants, and what it does not settle.

## 2. What exists today

Paths are in `packages/`.

- **The decision.** `Entitlements._judge` (`batten/src/batten/entitlements/_decide.py`) matches a row
  when `(subject_kind, subject)` is `("person", source.person(actor))` or `("group", g)` for one of the
  caller's groups. A batch actor is allowed without rows, and a service actor is refused.
- **`person(actor)` by host:**

| Host and profile | Roster or development person | Group person | Person only an invitation admits |
| --- | --- | --- | --- |
| Default (`entitlements/_values.py`, `_signed_in`) | `actor.subject` | `actor.subject` | n/a |
| Databricks App and embedded, either profile (`hosting/databricks/_invited.py`, `entitled_as`, wired in `_stage.py`) | `user:<email>` | `user:<email>` | `invited:<32 hex>` (`held["key"]`) |
| Local host, either profile (`hosting/local/_invited.py`, `LocalPeople.person`) | the fixture name | the fixture name | `invited:<32 hex>` |
| Local app runner (`hosting/local/_app_cli.py`, `worker_entitlements` with the default) | the fixture actor id | the fixture actor id | n/a |

- **The permanent id** (#319, `PersonIdentity.permanent_id`) is `workspace-user:<workspace user
  number>` for a roster or group person on Databricks, `local:<32 hex>` for a development identity,
  and `invited:<32 hex>` for an invited person. It returns `None` unless first admissions are on, and
  first admissions are on exactly on a shared installation (`_serving.py`, `SharedStore.open`).
  - The Databricks host could name the id on a per-person installation too. `_admission.permanent`
    reads the roster, the group guests and the invited door, and none of them needs first
    admissions.
  - The local host mints `local:` ids only for a shared data directory. `LocalTables.permanent_ids`
    raises on a per-person one, and the app runner mints none.
- **Where the two values agree:** only for invited people. For everybody else the grant names the
  login, while owner columns on a shared installation name the permanent id.
  - Batten's own shared fixture shows the split: `tests/apps/shared_host.py` grants `rowan`, and the
    same person's notes are owned by `local:<hex>`.
- **CONTRACT-035 states today's rule** in its row table and in decision rule 1. CONTRACT-036 rule 5
  says access records use the directory's `subject`, "what `Actor.subject` is, or would be". SD-034
  5.4 states the invited exception.
- **No link exists in code.** SD-039 3.10 (not accepted) designs `person-link`. The `linked`
  operation is decided by the coordinator of this item but is not in any record yet; this record
  assumes it is a declared mutation that the host runs as the batch actor after a link, with the
  earlier and the newer permanent id, as `joined` is run after a join.

## 3. The proposal

**Batten decides a person's grants by their permanent id, the same string it signs for them and puts
in `call.person_id`, on every host and every profile. A person for whom the host can name no id is
refused `entitlement_unavailable` (CONTRACT-035 rule 5).**

It is one rule, but per-person installations need two changes for it to hold:

- `permanent_id` stops returning `None` on a per-person installation. On Databricks that removes a
  check. On the local host and the app runner, `local:` ids are minted for every fixture person in the
  data directory, on either profile, as `minted` does today for a shared one.
- So `call.person_id` is set on a per-person installation too. There it names grants, not owners:
  owner columns there still hold native role names, and the `subjects` map still gives role to login.
  SD-035 3.10's sentence "None ... on an installation with a database role per person" changes.

Group rows do not change. A group is named by the id the host's identity provider reports.

### Alternatives

- **(a) Keep the login for workspace and local people, as today.**
  - Costs nothing now.
  - Leaves two values for one person in one application: the login in grants, the id in owner columns,
    realtime `to` (SD-040 3.7) and the rule 6 access record of a shared installation.
  - An application writing the access record would have to translate login to id, and batten gives it
    no way to.
  - SD-040 3.4 has the outside host read grant rows as the signed person, under a rule that compares
    `subject` with the signed subject. That rule can match only id-keyed rows, so a staff host could
    never adopt it.
- **(b) Accept both during a transition** (the subject set holds `(person, login)` and `(person,
  id)`).
  - It is one line in `_judge`, but it is two rules that never end: writers keep writing logins, and
    every reader of grant rows must handle both forms. That covers the start check below, a directory
    lookup, the `linked` operation and the access record.
  - A deny row keeps the weakness of its form: a deny written under a login still stops applying
    when the email changes.
  - SD-040 3.4's person-read rule still cannot match login rows.
  - Rejected.
- **(c) The permanent id everywhere** (the proposal). Recommended.

## 4. Grant writers

| Writer | Today | Under the proposal |
| --- | --- | --- |
| The application's own operations (a workspace owner adds a member, an administrator excludes someone) | the login of the person named | that person's permanent id |
| `joined`, after an invitation (CONTRACT-035, SD-034) | `person`, the permanent id | unchanged |
| Install files: seed sets | local only; `tables-migrate` refuses seed sets. The example's one seed row is a group grant | a person row names a `local:` id, which a seed file cannot know; seed person grants are refused |
| Operator commands | none writes grants | none |
| Tests, by SQL | logins | ids |

**The caller's own id** is `call.person_id`.

**Another person's id, for someone who has never signed in.** The host answers from what it already
holds. Nothing is bound at first admission, because that would keep the email as a second key until the
person arrived.

- **Roster person on Databricks.** The roster entry carries the workspace user number, so the id is
  known without a sign-in.
- **Local development identity.** The id is minted when the data directory opens, for every fixture
  person.
- **Invited person.** The id exists from the join, and `joined` is told it. Before the join there is
  no person to grant.
- **Workspace person admitted only by a group, who has never signed in.** The host holds nothing. The
  id has to come from the workspace directory: CONTRACT-036's `find_user_identities`, as the person
  asking, with their own forwarded token (SD-028). `UserIdentity` gains `person_id`, which replaces
  `subject` as the value rule 5 says to store.
  - No Databricks directory provider exists, so until one is built such a person can be granted only
    through a group, or after the operator puts them on the roster.
  - The host's service principal is never used for this lookup.
- **`context.person(subject)`** (the `people` capability, batch only) gains `person_id` from the same
  source, for an application that names people by login in its own data.

A staff member whom an operator names by email is therefore found by the roster or, once it exists, by
the directory as the person who writes the grant. Batten never turns an email into an id by itself.

## 5. A link

Statements about SD-039 3.10, checked against the record at `790e95bc`:

- Confirmed. After `person-link`, the new sign-in signs as the earlier id, and the newer id is never
  signed again.
- Confirmed. `person-link` starts `joined` for each admission it moves, so invitation allow rows are
  written again for the earlier id.
- Confirmed. Any other row the application wrote under the newer id, grants included, is left behind
  and matches nobody.
- **One correction.** A link joins two `invited:` ids only, because the outside signer signs no other
  prefix (SD-040 3.3). Invited people's grants are id-keyed under every alternative of section 3. So
  the proposal does not change what a link does to grants. It does not create a link for workspace
  people either.
- **What the application has to do.** In `linked`, rewrite every person row it wrote under the newer id
  to the earlier id, deny rows first. A deny row left under the newer id stops applying to that human
  at the link. Allow rows only lose access; deny rows lose an exclusion.
  - Batten does not move application rows. It knows the grant record's columns (CONTRACT-035) and could
    re-key that one record itself, but every other owner column is the application's.
  - One mechanism for both is simpler. The owner may still choose to have batten re-key the grant
    record in the same transaction as the link.

## 6. The form of the workspace id

The owner has an open question (SD-035 3.10, #319): whether a staff person's id, which holds the
workspace user number, may be shown to an outside person, or whether batten makes an opaque id for
workspace people, minted once and stored.

This record holds for either answer: it speaks only of "the permanent id SD-035 signs". Keying grants by
the id makes the question more pressing in two ways:

- **Grant tables would hold the workspace number for every staff grant.** Application code reads those
  tables, and the rule 6 access record copies them.
- **The lookup of section 4 changes.** With the number form, the roster and the directory give the id
  without stored state. With an opaque form, an id must exist before the person first signs in, so the
  roster load or the lookup has to mint and store one.

So the form must be decided before the lookup slice is built. Slice 1 does not depend on it.

## 7. Re-keying

No lasting installation exists; every deployed one has been deleted. A clean switch without migration
code is honest, with one guard:

- **The guard.** On the local host and the Databricks staff host, start reads the grant record as the
  batch identity. It refuses to start while any `person` row's `subject` is not of a permanent-id form
  (`umf_postgres/signing.py`, `PERSON` or `LOCAL`), and names the count. Nothing is lost silently. The
  outside host (SD-040 3.4) has no batch read and needs none: its rows are `invited:` already.
- **No re-key command.** It could re-key only roster people, whose number the roster holds. Group
  people's logins map to no stored id, because `people_seen` records ids only.
- **An operator of an existing installation** rewrites its person grant rows by hand, from the roster
  and the workspace directory, or installs again. The guard tells them which.

## 8. Security, both ways

**Keying by login, today:**
- **An email that changes** makes the person new to their grants. Their allows are lost, and so are
  their deny rows: someone excluded by a person row and admitted to the scope by a group row gets in
  after an email change.
- **An email given to another person** is refused on Databricks wherever the login pins are kept
  (`mismatch`, SD-022, `refuse_reused_logins`). On a deployment without the stores binding, the roster
  is the only guard, and a grant follows the login to whoever holds it.
- **Group people** have both problems for their person rows. Their group rows are unaffected.

**Keying by the permanent id:**
- **One human who signs in two ways is two people.** That is a staff account on the App and an
  invitation on the container host (SD-040 3.3).
  - A grant to one does not reach the other, which fails closed.
  - A deny row written for one does not exclude the other: an excluded staff person who also holds an
    invitation still reaches what the invitation grants. Invitations come only from people the
    application lets invite, and the outside host serves only the outside subset.
  - Both are true under login keying too, because the invited half is id-keyed already.
- **After a link,** deny rows under the newer id stop applying unless `linked` moves them (section 5).
- **The id is not a secret.** A writer who knows a number can grant it, exactly as with a login.
  Section 6 covers exposure.

## 9. Slices, tests and records

| Slice | Content | Days |
| --- | --- | --- |
| 1 | The decision. The source's `person` becomes `PersonIdentity.permanent_id` on every host, with `entitled_as` and `LocalPeople.person` removed. Ids are named on per-person installations, and the local host and the app runner mint `local:` ids for every fixture person. The start guard of section 7. Test fixtures re-keyed. | 1.5 to 2 |
| 2 | Lookup: `person_id` on CONTRACT-036's `UserIdentity` (local provider) and on the `people` capability's `Person`. | 0.5 to 1 |
| 3 | Records, guide and changelog (below) | 0.5 |

**Total:** 2.5 to 3.5 days. It comes after #315 and #319, which it builds on. The Databricks directory
provider is not in it.

**Tests:**
- The decision on every row of the section 2 table, with a grant under the login now refused.
- Per-person and shared, on both hosts.
- A person with no id is refused `entitlement_unavailable`.
- The start guard refuses a login-keyed row and names the count.
- A deny row still wins.
- Group rows unchanged.
- The CONTRACT-036 local provider returns `person_id`.
- Fixtures that grant by SQL (`tests/invited/shared_notebook.py`, `tests/invited/shared_requests.py`,
  `tests/hosted/test_own_operations.py`, `tests/local/release_fixture.py`,
  `tests/local/test_desk_entitlements.py`, `tests/apps/shared_host.py`) write ids.

**Records that change:**
- **CONTRACT-035:** the row table, decision rule 1, rule 6 (the access record names the person by their
  owner value: the native role per person, the permanent id when shared) and the seed rule.
- **CONTRACT-036 rule 5.**
- **SD-034 5.4:** the bullet "Entitlements are decided under the permanent id" loses its exception.
- **SD-035 3.10:** `None` on per-person.
- **The hosting guide and the approval desk README.**

**Assumed of the two applications being built on batten:** the coordinator has them read this record
before the owner sees it.
- **The first** runs on the local and Databricks hosts, on a shared installation, and later on the
  container host. Its owner fields hold the permanent id. Its own operations write person grants, today
  by login. It has a `joined` operation. Its operators name staff by email.
- **The second** declares entitlements and writes person grants by login. Its profile and hosts are
  not assumed.
- **What changes for each:** every person grant it writes takes the permanent id, from `call.person_id`
  or from a lookup, and a `linked` operation rewrites its rows after a link.
- **The examples in this repository** write group grants only. The approval desk's seed row is a group
  row, so they do not change.

## 10. The question for the owner

**When batten checks whether a person may act on a record, should it recognise them by the permanent
id it gives each person, the same one their own records are kept under, or by the name they sign in
with, as today for staff and development people?**

- **(c) The permanent id, everywhere.** Recommended. One value per person in grants, owner fields,
  realtime and audit. A changed email keeps both grants and exclusions. Costs 2.5 to 3.5 days and a
  change to every application that writes person grants.
- **(a) The sign-in name for staff and development people, as today.** No work now. Grants and
  records keep naming the same person two ways, and an email change drops that person's exclusions.
- **(b) Both, for a while.** Not recommended: two rules with no end date.
