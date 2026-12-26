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

**Status**: Accepted by the owner on 2026-12-25, with the four answers in section 10: the workspace id
keeps its form and is documented as not secret; grants are decided by the permanent id everywhere;
`call.person_id` reaches application code on per-person installations too, after every application is
told; and at a link batten moves a person's grants as well as their exclusions. Nothing is built; until
slice 1 lands the rule of section 2 stands. The record is read at main `780d1666`, with
[#319](https://github.com/DocumentDrivenDX/batten/pull/319) (`OperationCall.person_id`, at `dcaf24a0`),
SD-039 (#305, read at `c02adec1`) and SD-040 (#303, `14c6254a`).

**What depends on proposals.** SD-038 (the container host), SD-039 (invited people's merge, link and
end) and SD-040 (one release on two hosts) are proposed, not accepted: #344 returned them to proposed,
and draft #315 (SD-038 slice 1) stays a draft until the owner decides on hosts outside Databricks.
This record's slices 1, 2, 4 and 5 build on main as it is and need nothing from #315 or from the
three proposals. What the record says about `person-link`, `person-end` and the operator profile's
rights on the grant record (section 5, slice 3), and every mention of the outside or container host
(SD-040 3.3, 3.4, 3.7 and 3.9), applies only if the owner accepts SD-039 and SD-040; until then nothing
is built for it. `invited:` ids are on main already (SD-034 admission by invitation), so what this
record says about invited people's grants holds today.

## 1. The question

A CONTRACT-035 grant row names a person in its `subject` column. Batten compares that column with a
value it takes from the caller. Today that value is the sign-in subject for most people and the
permanent person id for people that only an invitation admits. Once #319 merges, an application's code
can read the caller's permanent id from `call.person_id`. An application that writes grants then has to
know which of the two values to store. It also has to know what happens to grants after an operator
links a second sign-in to an earlier person (SD-039 3.10).

This record asked whether batten should compare a person's grants with their permanent id on every host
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
- **No link exists in code.** SD-039 3.10, a proposal, designs two things: an
  automatic merge of a new sign-in into the person who holds its verified email, and the operator's
  `person-link` for two ids of one human that no email ties together. It also designs the optional
  `linked` step, which `person-link` starts after it commits. This record does not rely on any
  application declaring `linked` (section 5).
- **The login pins.** Where the stores binding lists `identity`, `identity_pins` maps each login to its
  workspace user number: the roster is pinned at start (`_stores.py`, `roster_pins`), and the door pins
  every person it admits, group guests included (`Door.admit`). Only a group person who has never
  signed in has no pin.
- **The map of installed people.** `execution(tables, people)` receives a map from each native role to
  its person's login. On Databricks it is the installation's `people` (`HostedTables.subjects`), which
  includes people added later with `person-add` (SD-031); each of those also has a row in
  `people_added` with their workspace user number. On the local host it is
  `application.native_people`, which `open` checks against the installation; the `LocalRuntime`
  constructor builds the execution with it, before `open` reads the data directory, where `minted`
  runs today. It is filled on a per-person installation and empty on a shared one. The factory's type is
  public: `LocalApplication.execution` and `DatabricksBindings.execution` are
  `Callable[[TablePort, Mapping[str, str]], Execution]`.

## 3. The decision

**Batten decides a person's grants by their permanent id, the same string it signs for them and puts
in `call.person_id`, on every host and every profile. A person for whom the host can name no id is
refused `entitlement_unavailable` (CONTRACT-035 rule 5).**

It is one rule, but per-person installations need three changes for it to hold:

- `permanent_id` stops returning `None` on a per-person installation. On Databricks that removes a
  check. On the local host and the app runner, `local:` ids are minted for every fixture person in the
  data directory, on either profile, as `minted` does today for a shared one.
- So `call.person_id` is set on a per-person installation too. **This changes what #319 promises, for
  every reader of `call.person_id`:**
  - Today (#319): `person_id` is the string the host signs for the person's table work, the owner
    value on a shared installation, and `None` on a per-person one.
  - Under this decision: `person_id` is the person's id, the value their grants name, on every profile.
    It is the owner value only on a shared installation. On a per-person installation nothing signs it
    and owner columns hold native role names.
  - `None` no longer means "per-person". It means a batch or service actor, or a host that can name no
    id.
  - Code written for both profiles that stores `call.person_id` in an owner column gets `None` today
    on a per-person installation. Under this decision it gets the id, and what happens depends on what
    guards the column:
    - Where an owner row rule guards the column, the write is refused at the write, loudly, as #319's
      forged-owner case is: the row names an owner that is not the native role writing it.
    - Where no row rule guards the column, and the application compares owners in its own code, the id
      is stored and matches nobody's role. That fails silently: the person does not see their own row.
  - **How an execution tells the profiles apart.** An execution never receives the installation's
    configuration, so it cannot call `shared_profile`. What it does receive is the map of installed
    people in `execution(tables, people)` (below). Today the local host fills that map on both
    profiles, from the release's installed people. Slice 1 makes it exact: the map is empty on a shared
    installation and filled on a per-person one, on every host, and the start refuses a per-person
    installation with no installed people. Code that must know the profile tests whether the map is
    empty. Code that stores an owner value takes it from the map on a per-person installation (the
    native role) and from `call.person_id` on a shared one.
  - The planners of every application that reads `call.person_id` are told this before it lands.
  - Signing does not change. The signers are attached only on a shared installation
    (`LocalTables.open` installs `identify` only with a signer, and `_serving.py` passes
    `signed_person` only when shared), so a per-person installation still signs nothing.
  - The owner accepted this change on 2026-12-25 (section 10, answer 3), on condition that every
    application is told first. #319 is the prerequisite: it adds the field and the method and fills
    them on the hosts it fills today, and it leaves `person_id` `None` on a per-person installation.
    Slice 1, a separate pull request after #319, sets it there. Neither needs #315: what #319 calls
    (`_admission.permanent`, `first_admissions`, `LocalPeople.permanent`, `minted`) is on main. Before #319 merges, its text
    says exactly that: `None` on a per-person installation holds until slice 1, which sets the id.
- **What the `Actor` carries after slice 1: unchanged.** Slice 1 changes what the entitlement
  source's `person(actor)` returns, not the `Actor`. `Actor.subject` keeps the sign-in principal:
  `user:<email>` on Databricks (`ForwardedPeople.identify` on main; draft #315, if it
  lands, removes it and builds the same `Actor` in `rostered` in `_admission.py` and `actor_of` in
  `identity.py`), the fixture login
  on the local host, and
  for a person only an invitation admits, what their door signs them in as today. The permanent id is
  not on the `Actor`; it is what `EntitlementSource.person(actor)` returns, which grant rows are matched
  against (section 2), and what `call.person_id` carries. An `EntitlementSource`'s `groups` callable
  receives the same `Actor` as today, so a role an application decides by principal, for example
  `fold_principal(actor.subject)` equal to a configured address, keeps working unchanged. Only person
  rows of the grant record change their key.
- **Realtime `to` is not changed by slice 1.** A realtime publish `to=` is compared by equality with the
  subscriber's `Actor.subject` (`realtime/sse.py` subscribes with `actor.subject`; `Broker._deliver` in
  `realtime/_broker.py` compares it with `to`). Slice 1 leaves the `Actor` alone, so after slice 1 `to=`
  still takes the sign-in principal: `user:<email>` on Databricks, the fixture login on the local host. A
  permanent id passed as `to=` matches no subscriber: nothing is delivered and `publish` returns 0, with no
  error. This is the same on per-person and shared installations. An application that publishes to the
  subjects of its view grants must hold each person's login beside their id, because the map of installed
  people is empty on a shared installation (below) and so cannot turn an id back into a login there.
  - Recommendation: key the subscription by the permanent id as well, so `to=` takes the same string as a
    grant's `subject` and `call.person_id`. The host already has the id when a person subscribes (the
    value `EntitlementSource.person` returns), so the change is to pass it to `broker.subscribe` instead
    of `actor.subject`. The operator's audience lists (`AudienceAccess`, which match `subject in
    audience`) would stay keyed by principal, as an administrator types them. That is about half a day
    and one more slice 1 item; it also changes what a subscriber's `subject` means in the broker's
    per-subject cap and in the `realtime:subscribe:<channel>` audit rows, which still name the actor.
  - **decision: owner.** Should a realtime publish `to=` take the permanent id from slice 1, replacing
    the sign-in principal, with the audience lists staying keyed by principal? Until the owner answers,
    this record's rule is the one above: `to=` is the sign-in principal.
- **The map of installed people carries the id.** On a per-person installation an application keeps
  its rule 6 access rows by matching grant subjects to native roles through the map it is given in
  `execution(tables, people)`. Today that map gives role to login.
  - If grants name ids and the map names logins, a deny row matches nobody in the map. The excluded
    person keeps their access rows, and the exclusion fails open at the row level.
  - So the same map changes: each role maps to the installed person as a pair, their permanent id and
    their login. There is no second map. The id matches grants; the login is what an administrator
    types and what is shown.
  - The Databricks host takes each installed person's id from the roster entry with the same login, or
    else from their `people_added` row's user number; both give `workspace-user:<n>`. Only an installed
    person with neither refuses the start. With UMF tables a group admits only added people and the
    registry is fixed at start, so the map is complete.
  - The local host needs the ids before it builds the execution, so either the execution is built at
    `open` instead of in the constructor, or the ids are minted in the constructor.
  - **This changes a public signature.** The factory's second argument becomes a map from role to a
    new public type, `InstalledPerson`, a frozen dataclass with two fields: `id`, the permanent id, and
    `login`, the installed subject. Every application's factory changes, shared ones too, although
    their map is empty.
  - **`login` is exactly the `Actor.subject` form, not folded:** `user:<email>` on Databricks, as the
    installation's `people` names the person and as the host matches `Actor.subject` against it, and
    the fixture login on the local host. An application may compare it with `actor.subject` by
    equality.
  - **The map is not live.** It is read once, when the host starts (the per-person registry is fixed
    at start, SD-035 section 2). A person added with `person-add` gets their `people_added` row at
    once but enters the map, and can read anything, only when the host starts again. The same map is
    passed at every call, so code that reads it at each call sees no change while the host runs.
  - On a shared installation nobody has a role of their own, so from slice 1 the map is empty there
    (today the local host still passes the release's installed people). That emptiness is the signal
    above.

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
    lookup, the re-key at a link of section 5 and the access record.
  - A deny row keeps the weakness of its form: a deny written under a login still stops applying
    when the email changes.
  - SD-040 3.4's person-read rule still cannot match login rows.
  - Rejected.
- **(c) The permanent id everywhere.** Chosen by the owner on 2026-12-25.

## 4. Grant writers

| Writer | Today | Under the decision |
| --- | --- | --- |
| The application's own operations (a workspace owner adds a member, an administrator excludes someone) | the login of the person named | that person's permanent id |
| `joined`, after an invitation (CONTRACT-035, SD-034) | `person`, the permanent id | unchanged |
| Install files: seed sets | local only; `tables-migrate` refuses seed sets. The example's one seed row is a group grant, but an application's local seed set may hold person rows, and its local tests start on them | a person row names a `local:` id, which a seed file cannot know; seed person grants are refused, and an application moves them to a write after open (below) |
| Operator commands | none writes grants | if the owner accepts SD-039, two, both SD-039's and run in the operator profile (ADR-025): `person-link` rewrites every person row naming the newer id, allows and exclusions, to the earlier id (section 5); `person-end` deletes the ended person's allow rows and keeps their exclusions |
| Tests, by SQL | logins | ids |

**The caller's own id** is `call.person_id`.

**Seed person rows and test fixtures on the local host.** A seed set is installed before any id is
minted, so it cannot name one. An application whose local seed set holds person rows keeps its group
rows and other records in the seed and writes the person rows after the host opens, as its batch
role, through the same writer it uses elsewhere. That writer takes each subject from the map of
installed people: the local host mints the `local:` ids when the data directory opens, before it
builds the execution (section 3), so the map the execution receives already holds every fixture
person's `InstalledPerson`. The ids stay the same for the life of the data directory.

**The local accessor for a fixture login's id.** Today `LocalRuntime.identities.permanent(actor)[0]`
(`LocalPeople.permanent`, `hosting/local/_invited.py`) returns `(id, "development")` for a fixture login
and `None` when the data directory is per-person, because it reads the ids minted for a shared directory
only. `identities` is an attribute of the runtime, not a public name (`public-api.json` lists
`LocalRuntime` only), and slice 1 does not remove `LocalPeople.permanent`: it removes `LocalPeople.person`.
So after slice 1 the call still works on a shared directory, which is where Atlas runs, and still returns
`None` on a per-person one. The record's answer for code that needs the id on either profile is a new
public method, `LocalRuntime.person_id(login: str) -> str | None`:
- it returns the `local:` id minted for the fixture login, after `open`, on a shared directory and on a
  per-person one, and `None` for a login that is no fixture person or for an invited person;
- it reads the same minted ids as the map the execution receives, so the two agree;
- the fixture loader and a detach command call it instead of reaching into `identities`;
- a test of a per-person installation may equally read `people[role].id` from the map the host hands
  the execution; the method is for shared directories, where that map is empty.

`identities.permanent` stays in slice 1 and is not a name to build on. **decision: owner.** Should
`LocalRuntime.person_id(login)` be public, and should `identities.permanent` be removed once it is?
Recommended: yes to the first; remove the second in the slice after Atlas has moved.

**A person row whose subject is no installed person.** After slice 1 the check at write refuses a person row
whose `subject` is not of a permanent-id form (section 7). Two cases:
- **`fabricated:<login>`, or any login, is refused at the write.** It is of neither form (`workspace-user:<n>`,
  `invited:<32 hex>`, or `local:<32 hex>` on the local host). The write fails, and the start guard refuses
  to start on a data directory that already holds such a row, naming the count. Atlas stops writing those
  rows.
- **A well-formed id of nobody installed is accepted.** The check tests the form and not whether the
  person exists, because it cannot read the installed people. For example `workspace-user:99` or an
  `invited:` id with 32 hex digits that no one holds writes without error and matches nobody. For a
  fabricated test person on a dev App, such an id is the stand-in that works on every host (a `local:` id
  is valid on the local host only). Atlas keeps the fabricated person's login in its own fixture record,
  and writes the stand-in id for the row.
- If UMF cannot state the pattern as a check (section 7), the write is not refused and the first answer
  becomes: the row is stored and every call on a resource it might apply to is refused
  `entitlement_unavailable`. Slice 1 settles which of the two holds before it lands.

**Another person's id, for someone who has never signed in.** The host answers from what it already
holds. Nothing is bound at first admission, because that would keep the email as a second key until the
person arrived.

- **An installed person on a per-person installation**, local or Databricks. Their id is in the map of
  installed people (section 3), as the pair id and login. A grant writer that runs for a person, in a
  hook or an operation, matches the login the administrator typed against that map and stores the id.
  It needs neither `context.person`, which is batch only, nor a directory. On a per-person installation
  everyone who can read is installed, so the map is complete for everyone who can read.
- **A person not yet installed on a per-person installation.** No application can get their id, under
  any slice of this record. The map holds installed people only and is read at start (section 3). A
  person `person-add` has just added has a `people_added` row, but the running host learns of it only
  when it starts again, and the people lookup of slice 2 reads the roster, the pins and the invited
  admissions, not `people_added`, and is batch only. So **advance exclusion of someone not yet
  installed is lost on a per-person installation, as it is on a shared one for someone the host has
  never seen**. An application that today accepts an exclusion of an unknown login has to refuse it,
  or keep it outside the grant record until the person is installed; which of the two is that
  application's owner's decision. What an administrator does instead:
  - The operator runs `person-add`, then starts the host again; only then is the person in the map,
    and only then can they read anything. Before the restart they read nothing.
  - The administrator writes the exclusion as soon as the host has started again. Between that start
    and the exclusion the person can read what allow rows already give them: what group allow rows
    give them, and nothing more where the application grants only by person rows, as an application
    that cannot use groups on its host does. An application that wants no window writes the person's
    allows only after the administrator has decided on exclusions.
- **Roster person on Databricks, shared installation.** The roster entry carries the workspace user
  number, so the host knows the id without a sign-in. Application code reaches it through
  `context.person` (below) or the directory.
- **Local development identity.** The id is minted when the data directory opens, for every fixture
  person.
- **Invited person.** The id exists from the join, and `joined` is told it. Before the join there is
  no person to grant.
- **Workspace person admitted only by a group, who has signed in before.** Where the login pins are
  kept, `identity_pins` holds their login and workspace user number. Decided with (c): the `people` lookup
  below reads it, so such a person can be named without a directory.
- **Workspace person admitted only by a group, who has never signed in.** The host holds nothing. The
  id has to come from the workspace directory: CONTRACT-036's `find_user_identities`, as the person
  asking, with their own forwarded token (SD-028). `UserIdentity` gains `person_id`, which replaces
  `subject` as the value rule 5 says to store.
  - No Databricks directory provider exists, so until one is built such a person can be granted only
    through a group, or after the operator puts them on the roster.
  - **The interim gap is in exclusions.** With login keying an administrator can exclude a group
    member by email before they ever sign in. Under this decision, until a directory provider exists,
    nobody can write a person row for someone the host has never seen, so a group-admitted person
    cannot be excluded in advance. They can be excluded from their first sign-in on, or the operator
    puts them on the roster first.
  - The host's service principal is never used for this lookup.
- **`context.person(subject)`** (the `people` capability, batch only) gains `person_id`, from the
  roster, the pins and the invited admissions, for an application that names people by login in its
  own data.

A staff member whom an operator names by email is therefore found by the roster or, once it exists, by
the directory as the person who writes the grant. Batten never turns an email into an id by itself.

## 5. A link

This section applies only if the owner accepts SD-039 (and, for the outside signer, SD-040); both are
proposals and nothing in it is built. The owner's answer 4 says what batten does at a link if one is
built. SD-039 3.10, at `c02adec1`:

- **An automatic merge moves nothing.** A new sign-in whose verified email one earlier person holds is
  bound to that person at its first admission. No newer id is ever minted, so no grant, exclusion or
  application row was ever written under one, and nothing moves. `linked` is not started.
- **`person-link` is the only move.** For two ids of one human that no email ties together, the
  operator's `person-link` binds the newer id's sign-ins to the earlier id; the newer id is never signed
  again. In its one transaction it moves the newer id's admissions and its grant rows (below). After
  it commits, it starts `joined` for each admission it inserted and then the release's `linked` step,
  once, if the release declares one.
- **A link joins two `invited:` ids only, because the outside signer signs no other
  prefix (SD-040 3.3). Invited people's grants are id-keyed under every alternative of section 3. So
  the decision does not change what a link does to grants. It does not create a link for workspace
  people either.

**What must hold when the application does nothing.** No application is assumed to declare `linked`
or to carry its own records over. A deny row left under the newer id would match nobody after the link,
so it would stop excluding that human (CONTRACT-035 rule 2), and an allow row left there would stop
working. Both are true under every alternative of section 3, because invited people's grants are
id-keyed already.

**Decided by the owner (2026-12-25): at a link batten moves the person's grants as well as their
exclusions.** The grant record is batten's contract (CONTRACT-035 fixes its columns), so batten moves
its rows itself, with no application code:

- **What moves.** Every row of the grant record with `subject_kind` `person` and `subject` the newer id,
  allow and deny, expired or not, gets the earlier id as its `subject`. Nothing else in the row
  changes, its `id` included. It is one statement, so there is one code path for every row.
- **In which transaction.** The link's own: the link binding, the moved admissions, the removals, the
  moved grant rows and the audit row commit together, or nothing does (SD-039 3.10). A failed move
  refuses the link and leaves both ids as they were.
- **A row written for the newer id while the link runs.** Locking the newer id's existing rows would
  not stop a new insert, so the link, under the application's join lock (SD-034 5.11, taken by
  SD-039 3.10), locks the grant record itself in `SHARE ROW EXCLUSIVE` mode before it moves rows. That waits for every grant write already in
  progress to commit, so the move sees its rows, and it holds every new grant write until the link
  commits. Grant writes pause for the length of one link, an operator command. No row written for the
  newer id before the link commits is left behind.
- **A row written for the newer id after the link.** A writer that still holds the newer id, from a
  form opened before the link, can insert under it after the link commits. That row matches nobody: an
  allow stops working and a deny excludes nobody. The check at write of section 7 tests only the form
  of the id, so it cannot refuse it; refusing it needs a check that reads `identity_links` at every
  person-row write. This record does not decide that; see section 10.
- **What the operator profile may do on the grant record.** This is SD-042's own rule. The rewrite at
  a link follows from the owner's answer 4 ("Grants too", section 10); the delete at `person-end`
  follows from SD-039 3.8 (at `c02adec1`). On a shared installation the operator profile may rewrite
  the `subject` of person rows for `person-link` and delete person allow rows for `person-end`, and
  nothing else on the grant record. SD-040 3.9 (at `14c6254a`) grants the operator profile its rights
  on `identity_links`, the audit, secrets and principals; it says nothing about the grant record, and
  this record does not cite it for that.
- **Ending a person.** SD-039's `person-end` deletes, in its own transaction, every row of the grant
  record with `subject_kind` `person`, `subject` the ended id and `effect` `allow`, and keeps their
  deny rows. An ended person is never merged into, and `person-end` clears their current address
  (SD-039 3.8 and 3.10). A human who returns is either a new person on a new invitation, with a new id
  and none of the old rows, or is linked back by the operator with `person-link`. A person linked back
  by the operator therefore holds only what new invitations give them, and every exclusion still
  applies.
- **When the earlier id already holds a row on the same thing.** Both rows are kept. Nothing is merged
  or deleted, because the decision already settles it: a deny wins over any allow (CONTRACT-035 rule
  2), and among allows the one that has not expired applies. So the result is the union of both
  sign-ins' grants, with every exclusion of either still in force. That is the safe answer for one
  human, and it needs no merge code. If an application's grant record declares a uniqueness rule that
  the move would break, the statement fails and the link is refused, naming the grant record; the
  operator settles the rows through the application and runs the link again.
- **What `joined` adds.** `person-link` still runs `joined` for each moved admission, which may write an
  allow row the move already brought over. A duplicate allow changes no decision.
- **The record of the move.** The link's audit row, `identity:linked` (SD-039 3.10), carries both ids
  and the counts of admissions and grant rows moved, with allow rows and deny rows counted apart. No row of the grant record is
  copied into the audit.

**What stays the application's choice: its own records.** Owner columns, and any record it keeps beside
the grant record, are the application's, and batten does not move them.

- Whether a linked person's records follow them, or a link is refused while the newer id owns records,
  is each application's policy. An application whose policy is to refuse needs the link stopped before
  it happens; today that is the operator's check before running `person-link`. `linked` runs after
  the link commits and is not that hook.
- **The access record of CONTRACT-035 rule 6 is one of the application's own records.** After a link the
  decision is right at once, but an application that keeps an access record must recompute it for the
  earlier id: until it does, a moved deny is not yet in the row-level backstop, and moved allows give no
  rows. It recomputes in its `linked` step, or in its operator's step after the link.
- **`person-end` leaves the application's access rows in place**, as a link leaves them. The decision
  stops allowing the ended person at once, because their allow rows are gone, but the access rows
  their earlier allows produced stay in the row-level backstop until the application removes them.
  An application that keeps an access record removes the ended person's rows itself, in its
  operator's step after `person-end`.
- **`joined` may run again for the same person.** At a link `person-link` runs `joined` for each
  admission it moves, so a person whose earlier admission already ran `joined` meets it again. Grant
  rows tolerate that (a duplicate allow changes no decision), but an application's own rows may not:
  a `joined` that inserts a record per person, such as a respondent row, inserts a second one. An
  application's `joined` handler must be safe to run again for the same person: it looks for the
  person's existing row first, or writes under a key that makes the second write a no-op.

The alternatives the owner did not choose: batten moving deny rows only, leaving allows to each
application; each application moving its rows in `linked`; refusing the link while a deny row names the
newer id; and doing nothing.

## 6. The form of the workspace id

**Decided by the owner (2026-12-25):** a staff person's id keeps its form, `workspace-user:<workspace
user number>`, and may be shown to an outside person. It is documented as not secret: it is not an
email and not a credential, and code compares it by equality and never parses it. No opaque id is made.

So the roster, the pins and a directory give a workspace person's id without stored state, and grant
rows and the rule 6 access record hold the workspace number for every staff grant.

## 7. Re-keying

No lasting installation exists today: the coordinator of this item stated on 2026-12-25 that every
deployed one has been deleted, which the repository cannot show. That, and not a missing mapping, is
why slice 1 builds no re-key command. A mapping exists: where the login pins are kept, `identity_pins`
gives every roster person and every group person who has signed in their workspace user number, and
on a per-person installation the map of section 3 gives every installed person's id. Only group people
who have never signed in are unmapped.

- **The guard, for the switch.** On the local host and the Databricks staff host, start reads the
  grant record as the batch identity. It refuses to start while any `person` row's `subject` is not of
  a permanent-id form (`umf_postgres/signing.py`, `PERSON` or `LOCAL`), and names the count. Nothing is
  lost silently. The outside host of SD-040 3.4, if the owner accepts it, has no batch read and needs
  none: its rows are `invited:` already.
- **A check where rows are written, for later.** A row an application writes after the switch must not
  turn into an outage at the next restart. Decided with (c): preparation and start require the grant record to
  declare a check on `subject` for `person` rows, matching the id forms, so a bad write is refused at
  the write (section 4 says what it refuses, `fabricated:<login>` included, and what it accepts, a
  well-formed id of nobody). That is one change to every application's model. Recommended if UMF's checks can state
  the pattern. If they cannot, the decision instead treats such a row as it treats an undeclared kind:
  every call on a resource the row might apply to is refused `entitlement_unavailable`, and the host
  keeps running. That fails closed, but one bad row then denies its resource to everyone.
- **If a lasting installation exists when the switch lands.** One planned lasting installation is a
  per-person installation whose administrators write exclusions, keyed by login today. Either the switch lands
  before it writes any person row, or its rows are rewritten once:
  - by its operator, in the operator profile, before starting the release that switches;
  - with a small command that rewrites each `person` row from login to id, through the map of
    installed people and `identity_pins`, and refuses, naming them, any login it cannot map. On a
    per-person installation that is every person who can be named, so it is complete;
  - about half a day. With a lasting installation, that command is the honest answer, not hand edits.
  - The alternative is each application's own upgrade step doing the same through the map: one copy
    per application, so not proposed.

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
  invitation on the container host (SD-040 3.3, a proposal), or on an invitation door on main.
  - A grant to one does not reach the other, which fails closed.
  - A deny row written for one does not exclude the other: an excluded staff person who also holds an
    invitation still reaches what the invitation grants. Invitations come only from people the
    application lets invite, and the outside host serves only the outside subset.
  - Both are true under login keying too, because the invited half is id-keyed already.
- **A grant is only as good as its move at a link.** A row left under the newer id stops applying; for
  a deny that lifts an exclusion. Batten moves every person row of the grant record in the link's
  transaction (section 5), so this does not depend on any application. The application's access record
  lags until it recomputes it (section 5).
- **No advance exclusion for a group-only person** who has never signed in, until a Databricks directory
  provider exists (section 4). Login keying can exclude them by email in advance.
- **The id is not a secret.** A writer who knows a number can grant it, exactly as with a login.
  Section 6 covers exposure.

## 9. Slices, tests and records

| Slice | Content | Days |
| --- | --- | --- |
| 1 | The decision. The source's `person` becomes `PersonIdentity.permanent_id` on every host (the `Actor`, and what a `groups` callable receives, do not change), with `entitled_as` and `LocalPeople.person` removed. Ids are named on per-person installations; the local host mints `local:` ids for every fixture person on either profile. The local host exposes, after `open`, the map it hands the execution, for an application's write after open and for tests (section 4). The app runner's `LocalIdentities` gains `permanent_id` and id storage in its data directory, so its `call.person_id` is filled at all. The map of installed people carries the pair id and login, from the roster or `people_added` on Databricks; the public factory signature changes to that pair, a new public type in `public-api.json`; and the local host builds the execution at `open`, or mints the ids in its constructor, so the ids exist first. The start guard and the check at write of section 7, which refuses a `fabricated:<login>` person row and accepts a well-formed id of nobody (section 4). `LocalRuntime.person_id(login)`, a public method that returns a fixture login's minted id on either profile; `identities.permanent` stays (section 4). Realtime `to` stays the sign-in principal in this slice; keying it by the id is a separate half day, only if the owner accepts it (section 3). Test fixtures re-keyed, per-person and shared on both hosts. | 2.5 to 3, plus 0.5 for realtime `to` if the owner accepts |
| 2 | Lookup: `person_id` on CONTRACT-036's `UserIdentity` (local provider) and on the `people` capability's `Person`, which also reads `identity_pins`. An application whose person rows name people by email can use it to rewrite them to ids before it takes slice 1; one that decides such a role by principal instead needs no id (section 9). | 0.5 to 1 |
| 3 | The grant record's person rows, allow and deny, moved in `person-link`'s transaction, with the counts in its audit row, and `person-end`'s delete (section 5), with SD-039's slices that build them; only if the owner accepts SD-039 | 0.5 |
| 4 | The re-key command (section 7), only if a lasting installation exists when slice 1 lands | 0.5 |
| 5 | Records, reference, guide and changelog (below) | 0.5 |

**Total:** about 3.5 to 5 days, slices 3 and 4 included. Slices 1, 2, 4 and 5 build on main as it is
and come after #319, which itself needs nothing from #315; nothing in SD-042 needs #315's identity
source seam. Slice 3 waits for SD-039.
The Databricks directory provider is not in it.

**Tests:**
- The decision on every row of the section 2 table, with a grant under the login now refused.
- Per-person and shared, on both hosts.
- A person with no id is refused `entitlement_unavailable`.
- `call.person_id` is set on a per-person installation and nothing is signed there.
- The start guard refuses a login-keyed row and names the count.
- The map of installed people gives each role its id and login, on both hosts. On Databricks, a person
  added with `person-add` gets their id from `people_added` and the start goes on; only a person with
  neither a roster entry nor a `people_added` row refuses the start.
- On the local host the execution receives the ids, so they exist before it is built.
- The local host's map after `open` gives each fixture person's `local:` id, the same after a restart, and
  a person row written from it after open is decided like any other; a seed set with a person row is
  refused.
- `InstalledPerson.login` equals `Actor.subject` for the same person on both hosts.
- The re-key command rewrites every person row of a per-person installation and refuses a login that is
  not installed.
- `person-link` moves the newer id's allow and deny rows in its transaction: a later call by that human
  is still excluded where either id was excluded, and allowed where either was allowed and neither
  excluded. A row the earlier id already held stays; nothing is deleted.
- A move that breaks a uniqueness rule of the grant record refuses the link, and both ids are as they
  were.
- The audit row of the link carries the two counts.
- `person-end` deletes the ended id's person allow rows and keeps its deny rows; a later sign-in with
  the ended person's address is not merged into them; a person linked back by the operator and
  invited to one scope reaches only that scope and is still excluded where they were.
- A login written into a person row after the switch is refused at the write, or refuses only the calls
  it might apply to; the host still starts. A `fabricated:<login>` row is the same case; a well-formed id
  of nobody installed writes and matches nobody.
- `LocalRuntime.person_id(login)` returns the minted id for a fixture login on a shared and a per-person
  directory, the same after a restart.
- A realtime publish `to=` the sign-in principal reaches that person's subscription, and `to=` a
  permanent id reaches none (or, if the owner accepts the change, the reverse).
- The people lookup names a group person who has signed in, from `identity_pins`.
- A deny row still wins.
- Group rows unchanged.
- The CONTRACT-036 local provider returns `person_id`.
- Fixtures that grant by SQL (`tests/invited/shared_notebook.py`, `tests/invited/shared_requests.py`,
  `tests/hosted/test_own_operations.py`, `tests/local/release_fixture.py`,
  `tests/local/test_desk_entitlements.py`, `tests/apps/shared_host.py`) write ids.

**Records that change:**
- **CONTRACT-035:** the row table, decision rule 1, rule 6 (the access record names the person by their
  owner value: the native role per person, the permanent id when shared), and a new rule that a seed set
  cannot hold a person row (hosted installs already refuse every seed set, `refuse_seed_sets` in
  `_data_commands.py`).
- **CONTRACT-036 rule 5.**
- **SD-034 5.4:** the bullet "Entitlements are decided under the permanent id" loses its exception.
- **SD-035 3.10:** `None` on per-person.
- **SD-039 3.10, if accepted:** already says that `person-link` moves the grant record's rows in its transaction
  and counts them in `identity:linked`; it gains the allow and deny counts apart. SD-039 3.8 already
  says that `person-end` deletes the person's allow rows and keeps their exclusions.
- **CONTRACT-001:** what `execution(tables, people)` receives, that the map is read at start, the local host's read of it after `open`, its new public type `InstalledPerson` in
  `scripts/public-api.json`, and what `person_id` means (section 3),
  with #319's notes on `PersonIdentity` and `OperationCall` in `scripts/api_notes.json`, the regenerated
  API reference and #319's changelog line.
- **The hosting guide and the approval desk README.**

**Assumed of the two applications being built on batten,** as read from inside each before the owner
answered:
- **The first**, as its planner read it, runs only shared installations: the local host, the staff App
  on Databricks in the embedded shape, a detached embedded host later, and the container host for
  outside people (SD-038, a proposal; not built). Its owner fields hold the permanent id.
  - No operation used in real work writes grants yet. Its fixture loader writes allow rows under the
    fixture login. Planned writers are an import, account setup and invitations.
  - `joined` is planned for invitations on the container host, not built. It has no `linked`.
  - It writes no deny rows and plans none: revoking removes rows.
  - **For any application:** a person row of the grant record that names someone by principal, such
    as `user:<email>`, matches nobody once slice 1 lands, and what it allowed is refused. That fails
    closed, but where the row is an owner's it locks the owner out. Before taking slice 1 the
    application either rewrites such rows to ids, from the roster or the people lookup of slice 2
    (which names anyone who has signed in), or stops deciding that role by a person row and decides it
    by principal in its `groups` callable, which slice 1 leaves unchanged (section 3).
  - It runs two releases, as its reader read it at its main. The authoring release names its owner and
    its reviewers by `user:<email>`. Its reviewers are already a roster role decided by principal, and
    it is moving its owner to the same: a roster role held by whoever's principal, folded with
    `batten.permissions.fold_principal`, equals a configured address. So it needs no id for its owner
    and no ordering of batten's slices. Its own ordering is that none of its pins takes slice 1 until
    that change has merged.
  - Its tracker returns a respondent's own row key, never a person id, so it shows no staff id to an
    outside person (section 6).
  - Assigning other staff members by email, planned for later account setup, needs the same: the
    person on the roster or already signed in, until a Databricks directory provider exists. Which to
    rely on is that application's owner's decision, not batten's.
  - Its `joined` inserts a respondent row per person. Since a link runs `joined` again (section 5),
    that handler must be made safe to run again for the same person, or a link gives the human a
    second respondent row.
  - Whether it carries a linked person's records over or refuses such links is its own open question.
    Its grants move with the person at a link in either case (section 5); nothing here depends on
    its answer.
  - `call.person_id` on per-person installations changes nothing for it. Its planner sizes the switch
    at about half a day with the grant subject behind one function. The switch must land before its
    first lasting installation with real staff grants. The start guard would refuse its present local
    data directories and its development App, which are throwaway.
- **The second**, as read from inside it, runs only per-person installations, on the local host, the
  Databricks App and the embedded host. It has no invitations, no `joined` and so no link.
  - **It writes person allow rows as well as deny rows.** Who may change access is decided by person
    `manage` allow rows. On Databricks its loader turns every group allow into a person allow, because
    the host knows none of its teams. Its exclusions are person deny rows keyed by the login an
    administrator types. So the owner-lockout warning given above for any application applies to it in
    full: after slice 1 its `manage` rows under a login match nobody and nobody may change access.
  - Its local seed set holds person rows (the administrator's allows and two exclusions), and its local
    tests start on them; they move to a write after open (section 4).
  - It decides access in its own code, by matching grant subjects to roles through the map of
    installed people, and writes the access rows its row rules read. It needs the map of section 3;
    without it, its exclusions would fail open at the row level.
  - It accepts today an exclusion of a login it has not seen. That cannot be kept under id keying
    (section 4); whether it is refused instead is its owner's decision.
  - **Its change comes in two parts.** Part A lands before its batten pin moves and changes no
    behaviour: person rows out of the seed set and written after open; one function that turns a login
    into a grant subject and back, the identity until slice 1; its reader policy kept keyed by login,
    with subjects translated before it; and the rule for an exclusion of an unknown person. Part B
    lands in the same pull request as the pin move to the release with slice 1: the map's new type,
    readers of the login taking `InstalledPerson.login`, its check against excluding oneself compared
    with `call.person_id`, and the tests. About a day for part A and half a day to a day for part B,
    within its reviewer's 1.5 to 2 days. Any data directory or installation holding login-keyed rows
    when part B lands is installed fresh, or needs slice 4 first.
- **What changes for each:** every person grant it writes, and the subject rule of its grant writers.
  The subject becomes the permanent id, from `call.person_id`, the map of installed people or a
  lookup.
- **The examples in this repository** write group grants only. The approval desk's seed row is a group
  row, so they do not change.

## 10. The owner's answers

The owner answered on 2026-12-25:

1. **May an outside person be shown a staff person's id, which holds their workspace user number?**
   Yes; it is documented as not secret (section 6).
2. **Should batten decide grants by the permanent id on every host, instead of the sign-in name?** Yes,
   the permanent id everywhere: option (c) of section 3. With it come the map of installed people
   carrying each person's id (3), the people lookup reading the login pins (4), and the start guard,
   the check at write and the one-time re-key command (7).
3. **May the permanent id also reach application code on installations with a database role per
   person?** Yes, after every application is told. This amends what #319 promises: from slice 1,
   `call.person_id` is set there too, as the id grants name, while records' owners there stay database roles (section 3).
4. **At a link, does batten move only the exclusions, or the grants too?** Grants too (section 5). The
   record had recommended exclusions only.

**Not decided.**
- Whether a realtime publish `to=` takes the permanent id from slice 1 (section 3). Recommended: yes,
  about half a day. Question: key realtime subscriptions by the permanent id, and leave audience lists
  by principal?
- Whether `LocalRuntime.person_id(login)` is public and `identities.permanent` is later removed
  (section 4). Question: is a new public local accessor acceptable?
- Whether a person row naming an id that `identity_links` has already rebound is
refused at the write (section 5, a row written after the link). The check of section 7 tests the form
of the id only; refusing a rebound id needs a check that reads `identity_links` on every person-row
write, which none of the four answers settles.
