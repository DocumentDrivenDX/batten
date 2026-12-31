---
ddx:
  id: SD-022
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
    - id: CONTRACT-023
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: CONTRACT-036
      kind: informed_by
    - id: SD-028
      kind: informed_by
    - id: batten.databricks-remaining-work
      kind: informed_by
---

# SD-022: A person's groups for a prepared worker, and admission by group, on the Databricks host

**Status**: Proposed. The owner decided admission by group on 2026-12-17 (below). Slice 2, admission by
group with the login pin and `not_known` for a job, is built ([#193](https://github.com/DocumentDrivenDX/batten/pull/193)), and
so are slice 3, in [#194](https://github.com/DocumentDrivenDX/batten/pull/194) and [#198](https://github.com/DocumentDrivenDX/batten/pull/198), which asks in the
Databricks authenticator, slice 4, realtime channels that ask again
([#205](https://github.com/DocumentDrivenDX/batten/pull/205)), and slice 1, the person's groups for a prepared
worker (`groupNames`, [#206](https://github.com/DocumentDrivenDX/batten/pull/206)). Nothing of it has run on a workspace.
The prepared worker is since removed (SD-037 section 4). `groupNames` now reaches only `/session`, so
sections 1, 3.1 and 3.2 are a record. Admission by group (3.3) stands, on installed UMF tables: with a
role for each person it admits only people the operator added, and on a shared installation (SD-035)
anybody in the group.
It adds to the group claims of
[CONTRACT-001](../contracts/CONTRACT-001-public-host-api.md) and covers R11 of the
[remaining-work record](../databricks-remaining-work.md). It was first proposed in
[#155](https://github.com/DocumentDrivenDX/batten/pull/155). This text revises that proposal against
main at `307fb56a`, and holds what the owner decided on 2026-12-17 and 2026-12-18.

### What the owner decided

| Decided on 2026-12-17 | What follows here |
| --- | --- |
| Being in a group in the identity store is what admits people | Admission by group (3.3) is the way to let people in |
| Configuration binds an application's roles to groups | `groupRoles` in the approved environment. It also says which groups admit: without `admit` a group admits nobody |
| Nobody is added by name | The roster may be empty. It stays for deployments that have one. With UMF tables the operator adds each person by name (2026-12-18, below) |
| An application's administrator does not admit people from inside the application, and does not manage the admitting group | There is no such call here, and [SD-032](SD-032-managing-groups-and-members.md) excludes every group in `groupRoles` from its actions |
| Admission by group with UMF tables waits | Refused at start until UMF supports one shared database role with a signed person. That is resumed and designed in [SD-035](SD-035-a-person-added-while-the-host-runs.md), not built. It is not part of this design |
| Spare database roles are rejected | [SD-031](SD-031-people-added-after-a-table-install.md) is on hold, and nothing here depends on it |

### What the owner decided on 2026-12-18

This replaces the row above on admission by group with UMF tables.

- **With UMF tables, a group admits only people the operator has added.** A person in an admitting group is
  let in only if the operator has already added them, that is, their database role already exists. Nobody
  is created from group membership.
- **The operator adds a person with one small command.** It is `tables-migrate --add-person`, designed in
  SD-033 and built (#204).
- **The first deployment has two people, fixed when its tables are installed.** It needs none of this.
- **One shared database role with a signed person is paused by the owner.** UMF's first slice of it is
  merged and stays. Nothing more is built there, and nothing here waits for it. *On 2026-12-21 the owner
  resumed it, for installations that choose it at install; the design is
  [SD-035](SD-035-a-person-added-while-the-host-runs.md), and with it a group admits anybody in it to such
  an installation.*
- **Without UMF tables** a group admitted people without naming them, as slice 2 built it (#193). That
  went with the prepared worker.

## 1. Why

A prepared worker decides its rules from the identity the host passes it. The UMF engine reads
`user.groups` from `identity.attributes`. On the local host, the prepared manifest's actors carry
those attributes, fixed at build time. On the Databricks host, `HostedWorkerPostgres` passes
only the person's entry: `{id, key, email, name, roles}`. There are no attributes, so every rule
that names a group is false there.

The host already reads the groups. In `token` mode, `WorkspaceMe` asks the workspace's SCIM `Me`
with the person's own token. The host keeps the group ids beside its verification cache, for 60
seconds. They drive `groupRoles` (#62) and entitlements
([CONTRACT-035](../contracts/CONTRACT-035-resource-entitlements.md)). They never reach the worker.

A group also admits nobody. `groupRoles` gives roles only to people already on the roster, and the
roster is part of the approved environment. So every new person needs a new environment and a
redeploy. With admission by group (R11), the operator, or somebody they named for it, adds a
person to a workspace group and that is all.

The first consumer is an application on Databricks Apps that is moving its records onto a Batten host in
the same App. Its records rules name groups:

- `group:editors` may change everything;
- a record may be shared with `group:<name>`, which a person types.

Today the application's own server reads each person's groups from `Me` and checks these itself. On
Batten the worker must see them.

### What main has that this must fit

- **A directory.** `batten.directory` ([CONTRACT-036](../contracts/CONTRACT-036-identity-directory.md),
  [SD-028](SD-028-identity-directory-provider.md)) lets an application name people and groups. It
  admits nobody. The local host has a provider; Databricks has none.
- **Groups on the local host.** `memberships`, or a fixture actor's `groups`, answer both entitlements
  and the directory. There a group's id and its name are one value.
- **A job's question about a person.** `context.person(subject)` (#144, #160) is merged. `None` means
  "not admitted", and "no answer" is an error that must never be read as `None`
  ([CONTRACT-021](../contracts/CONTRACT-021-background-runs.md) rule 5). On Databricks `PinnedRoster`
  answers from the roster alone.

### What a workspace showed

A check on the dev workspace with one person observed the following
([SD-028, section 8.1](SD-028-identity-directory-provider.md#81-what-the-check-found)).

- The token an App forwards can read the person's own `Me`. With every scope the App accepted, it could
  read nothing about other people or other groups.
- The forwarded email equals the workspace login exactly. Every login seen was lower case.
- **The workspace's `Me` decides which groups are seen.** For that person it named two groups, and the
  account's `Me` named seven, with one in common. The forwarded token cannot read the account's `Me`.

Admission by group needs only the person's own groups, from `Me`. So it needs no scope beyond what
`token` mode already uses, and no right to read the directory. The second observation supports
comparing the two values exactly, as the host does now, with no change of letter case.

The third limits what can admit: **a group that the workspace's `Me` does not name admits nobody.** Before
an operator marks a group, somebody in it should sign in and see that the workspace names it.

Not known: whether an account group appears in the workspace's `Me` once it is assigned to the workspace,
whether the workspace's `Me` lists nested groups (the account's `Me` listed a nested group made in
Databricks as `indirect`, [SD-028 section 8.1](SD-028-identity-directory-provider.md)), whether it reports `active`, how long the
workspace takes to show a change of membership, and how often it lets one person call `Me`. A new group made
in Entra did not reach Databricks within 67 minutes, so it is not known either how an Entra group's nesting
shows once it is added there.

### A finding on main: what asks again while a stream is open

Tests on main, with a controlled clock, show the first two. The third is tested for following, and read
from the code for a turn. The fourth is read from the code.

- **The agent session stream over HTTP ends for a revoked person on the local host**
  (`GET /api/agent/events`). Tether's event route runs the authenticator again for each event and each
  15-second heartbeat. The first event after the revocation is not delivered, or the next heartbeat ends
  the stream. This holds when the application's resolve function uses `identities.resolve`.
- **A realtime channel ends there too**, at the recheck every 15 seconds. It did not when this was first
  written: #182 and #185 fixed it. The route now calls its `resolve` again. On Databricks that returns the
  actor stored when the stream opened, so it learns nothing new, as in the fourth point.
- **In the process, nothing asks.** A strict expected failure in
  `tests/local/test_local_revoked_streams.py` records it, and slice 3 turns it into a passing test.
  `AgentRuntime.client(actor).follow` goes on delivering after a
  revocation, and the gates of a running turn do the same. The gates ask the ledger, entitlements and the
  application's hook, where there are any (`batten.tether` `_policy.py`). None asks whether the host still
  admits the person. A turn's tool calls are checked, by `Host.invoke`. Slice 3 adds the gate.
- **On Databricks the authenticator runs as often, and learns nothing new.** It does not call
  `identities.check`. It returns the actor the gate stored on the request when the stream opened
  (`agent_route` in `hosting/databricks/_agents.py`), and looks up that person's roles. That does no harm
  today, because the roster cannot change while the host runs. With admission by group it would not
  notice that someone has left the group. So slice 3 changes it too.

## 2. What does not change

- Groups are read only in `token` mode, from `Me` with the person's own token. A header such as
  `X-Forwarded-Groups` is never read. The service principal never reads them.
- `groupRoles`, keyed by SCIM id, works as it does now. So does the entitlements read.
- Every request needs a verification at most 60 seconds old. A failed read refuses the request.
- With neither new setting, nothing changes: no `groups` attribute and no admission by group.
- The roster wins. A person on it is decided by their entry, and groups only add roles.
- A batch actor has no groups.

## 3. Design

### 3.1 Which groups the worker sees

`Me` gives each group as `{value, display}`: a SCIM id and a display name. An application needs each
of them for something different:

- **The id** is what Batten stores and compares. An entitlement row for a group holds it
  (CONTRACT-035), and `GroupIdentity.id` in the directory is the same value (CONTRACT-036). It does
  not change when a group is renamed.
- **A name** is what a release's rules and people who type can use. An id differs per workspace and
  means nothing to them.

Locally the two are one value. If the Databricks worker saw only names, an application that stores
`GroupIdentity.id` and compares it with `user.groups` would work locally and fail on Databricks.

**So `user.groups` holds the ids, and the names the operator allows, in one sorted list without
duplicates.** On both hosts, a stored id matches, and so does a name the release's rules use.

The operator turns it on with a new optional `groupNames` in the approved environment. It
applies only to a prepared worker. A deployment that serves UMF tables has no worker, and its
tables never read the list, so there it has no effect on what they decide.

| `groupNames` | The worker sees, for the person |
| --- | --- |
| absent | no `groups` attribute (today) |
| `[{"group": "<SCIM id>", "name": "editors"}]` | the id of every group, and the `name` of each listed one. An empty list gives ids alone |
| `"workspace"` | the id and the display name of every group |

The list form is the one to recommend. It survives renames, keeps the release's rules the same in
every workspace, and reveals no other group's name. It does reveal the other groups' ids, which are
numbers. The `workspace` form is for applications whose people name groups by typing them, as the
first consumer's sharing does. With it, whoever can rename or create a workspace group can change who a rule
names.

Rules:

- **List form.** A `name` is a slug of up to 64 characters that starts with a letter, so it can never
  equal an id. Ids and names are each unique. An id is the same digit string `groupRoles` takes.
- **`workspace` form.** A display name must be printable and at most 256 bytes, and must not be all
  digits. Any other is left out, and its id still passes.
- More than 1,000 groups is a failed read, as is an answer over the 64 KiB that `WorkspaceMe` allows.

**What an application stores.** Always the id:

| It wants to | It uses |
| --- | --- |
| Give a group access to a resource | An entitlement row with `GroupIdentity.id`. The host decides it, and the worker needs no group at all |
| Keep a group in a record and compare it in a rule | `GroupIdentity.id`, against `user.groups` |
| Name a fixed group in the release's rules | The mapped `name` |
| Let a person type a group's name | The `workspace` form. The name stays in the application's own rules and is never put in an entitlement row |

One difference between the hosts remains. Locally a name put in an entitlement row works, because it
is also the id. On Databricks it matches nobody. An application's tests should use local groups whose
ids do not look like names, for example `g-1`.

On Databricks an application can learn only the ids of the person's own groups, because the forwarded
token shows no others. An operator supplies any other id.

`WorkspaceMe` keeps the display names it already receives. The verification cache holds `{id:
display}`, not ids alone.

### 3.2 Passing them to the worker

`HostedWorkerPostgres._identity_input` adds `attributes.groups` when `groupNames` is set:

```json
{"identity": {"id": "...", "key": "...", "email": "...", "name": "...", "roles": ["member"],
              "attributes": {"groups": ["123456789012345", "editors"]}},
 "now": "..."}
```

- The groups are the ones last read for this person, so the rule and the roles agree.
- The snapshot operation gets the same identity, so what a person sees follows their groups.
- A batch actor gets `"groups": []`.
- **The receipt identity adds the same list**, as it already does the roles. A retry with the same key
  after the list changed is refused as `invocation_conflict`, and the first outcome cannot be looked
  up with that key. The list has every id, so joining or leaving **any** group does this, also one
  that no rule names. In the `workspace` form a rename does it too. This is accepted: it can only
  refuse, and only a retry that spans the change.

On the local host, entitlements and the directory read an actor's `groups`, and the worker's rules
read its `attributes.groups`. Slice 1 refuses a fixture actor that declares both with different
values, so a local test cannot pass on a disagreement.

### 3.3 Admission by group (R11)

A `groupRoles` entry may also say `"admit": true`. A person who is not on the roster is then
admitted when:

1. the deployment is in `token` mode (start is refused otherwise);
2. the forwarded email and user id have the form a roster entry must have, and agree with `Me`'s
   answer to the forwarded token. An answer that says `active: false` is refused;
3. their user id is not on the roster under another login. If it is, they are refused as `mismatch`,
   and the operator corrects the entry;
4. their groups, as read now, include an admitting group;
5. their login is not pinned to somebody else (3.4).

Such a person:

- gets the roles their groups grant, and nothing from the roster;
- has subject `user:<email>` and session the forwarded user id, as a roster person has;
- has key `workspace-user:<workspace user id>`, which is the same on every visit. A roster entry may
  use a key with that prefix only for its own user id, and start is refused otherwise. So the two can
  never collide, and an operator who later puts the person on the roster can keep their key.

`access.use` may then be empty, which the host refuses today. The App's own permissions in the
workspace still decide who reaches the App at all. This is a second check, not a replacement.

**Who can add people.** The operator manages the admitting group, with those the operator names for it in
the workspace or the identity store, and nobody else. The application's administrator is not one of them.
Who may manage that group is set there, outside the application, and Batten neither reads nor changes it.
Inside the application nobody can touch the group: SD-032 excludes it from its actions. Whoever can change
its membership decides who gets in, so before marking a group with `admit` the operator checks who manages
it.

**With UMF tables, only people the operator added.** There each person needs a PostgreSQL role of their
own, and nobody is created from group membership. A group admits there only a person the operator has
added with `tables-migrate --add-person` (SD-033), under the workspace user id they sign in with; anybody
else in the group is refused as `not_added`, or `mismatch` for another user id (decided on 2026-12-18,
question 4). That includes every release that declares its own operations.

### 3.4 What pins a person

The subject is made from the login, and entitlement rows and the application's records hold the
subject. If a login passes to another person in an admitting group, that person would match the first
one's rows. The roster pins a user id for each login and so refuses them. A group pins nothing.

**So the host keeps a pin: one row for each application and subject, with the workspace user id, and
when that person was first and last admitted.** It is in the stores schema (ADR-021), beside the
host's other state, and every instance shares it. `admit` without a stores binding refuses the start.

- The pin is checked and `last admitted` is written in one statement, at each read of `Me` that
  admits. The first visit creates the row.
- A different user id for a pinned login is refused as `mismatch`. If the row cannot be read or
  written, the request is refused.
- At start the host writes the roster's own pins. A roster entry replaces an older pin, because an
  operator approved it. A person who moves from the roster to a group therefore stays pinned.
- The pin holds no database role. With UMF tables the role comes from the operator's
  `tables-migrate --add-person` (SD-033), which records the user id beside it, and the gate compares
  that too.
- Nothing removes a pin by itself.

**What the operator does when a login passes to another person**, also when the new person goes on the
roster:

1. Remove or reassign what the old subject holds: entitlement rows first, then the application's
   records. Only the application knows where those are.
2. Put the new user id on the roster, or release the pin with
   `batten-databricks person-release <login>`. The command prints the stored user id and dates, and asks
   for that id before it deletes the row.

Step 2 is also needed when the same person was removed from the workspace and added again with a new
id. Whether a workspace does that is not known (SD-028, section 8, question 6).

**What a pin does not cover.** A login that was given access and never signed in has no pin. If it
passes to somebody else first, that person gets the access. An application should store the
directory `id` beside the `subject`, as SD-028 says, and show when they differ. Not reusing logins
avoids all of this.

### 3.5 How long an admission lasts

An admission is worth one read of `Me`, for 60 seconds. Today only a new request reads again. An
agent turn or a followed stream can last much longer, and for a person off the roster there would be
no entry left to check.

**`identities.check` reads again when the last read is too old, with the token the request or the turn
still holds.** The host already holds it: to the end of the response for a request or a stream, and for
a turn through `TokenVault.lend`. It is held at most 900 seconds by default, and never past its own
expiry. It is the same `verified` call the gate makes, so the same rules, pin and audit apply. With
no token, or a failed read, a person off the roster is refused.

| What outlives 60 seconds | What happens to a person admitted by a group |
| --- | --- |
| **An ordinary call** | The host checks again after the provider answers. It reads again if needed. If that is refused, a change reads `uncertain` with `authority_revoked`, as for any lost authority today |
| **An agent turn** | The next check reads again, and the turn goes on. If the person has left the group, the first gate after the 60 seconds is refused and the turn ends. When the token is gone the turn can go on for up to 60 seconds, and then ends the same way. The person sends again in a new request |
| **A followed session stream** | Over HTTP the authenticator asks at each event and each 15-second heartbeat, so a quiet stream ends too. An event that is refused is not delivered. Each delivered event still has its one required row. The stream closes with no error frame, and the page opens it again with a new request. A follower inside the process is asked by the policy, at each event |
| **A realtime channel** (`GET /api/realtime/{channel}`) | As the code is, they never get one. The channel asks whether the subject is in `deployment.identities`, the roster, when it opens and every 15 seconds. It never calls `identities.check` and never reads `Me`. It calls `resolve` again too, which returns the stored actor. Until slice 4, a release that declares `realtime` refuses to start with `admit`. With slice 4 it goes on and ends as a session stream does |
| **A background run** | Nothing. It acts as the application's batch identity and not as the person who started it (CONTRACT-021 rule 2). It ends as it would have |

Five details make this true:

- **The agent policy must ask**, for turns and for followers inside the process. `BattenPolicy` gets one
  more check, ahead of the others at every gate: is this person still admitted? A batch actor is not asked
  about. Within 60 seconds it reads memory only. A refusal is `policy_denied`.
- **The authenticator on Databricks must ask too.** `agent_route` asks the same question before it returns
  the stored actor, and reads `Me` again when the last read is too old. Without that, the lookup of the
  person's roles would fail when their entry leaves the view below. That would end the stream after one or
  two windows for everyone admitted by a group, also for those who are still in it. `HostAuthenticator`
  takes a plain function today, so it needs an optional one that can wait for the answer.
- **The realtime route must ask too.** Looking in the view below instead of the roster is not enough: the
  entry would run out, and the stream would end one or two windows after it opened. So the route asks
  the same question as the agent policy, for its actor, when it opens and at each 15-second recheck,
  before the audience and the ledger. The request still holds the token, so the answer can be read
  again. An audience of `everyone` then means the roster and the people in the view. A refusal ends
  the stream and is recorded as `revoked`, as today. The same rule holds for a broker the operator
  supplies, because the route asks and not the broker.
- **The worker keeps the entry a little longer.** Its `principals` become a view: the roster, plus
  people admitted by a group. An entry stays in the view for one more window after it stops admitting,
  as the groups for entitlements do now. `_accepts` then never refuses a call that `check` has just
  allowed. The view admits nobody by itself.
- **A roster person benefits too.** The roles a group grants them lapse after 60 seconds in a long turn
  today. The same second read keeps them. If it fails they keep their roster roles only.

### 3.6 What a job can know

A job has no person's token, and nobody else may read a person's groups. So a job cannot know whether
somebody off the roster is in an admitting group. The pin says that a person was admitted once, and
when. It does not say that they still would be.

On a deployment where a group admits, `context.person(subject)` answers:

| The subject | Answer |
| --- | --- |
| On the roster | `Person`, with `roles_complete` false, as today |
| `user:<email>`, not on the roster | `PeopleError("not_known")`, whether or not they have a pin |
| Anything else, such as the service principal | `None`, as today |

- `not_known` is a new code. Today `PeopleWiring.person` turns every error of a roster into
  `unavailable`. It must let this one through. `unavailable` would be true but unhelpful: that one may
  pass, and a job should fail on it. `not_known` stays the same however often the job asks. Neither
  means "not admitted".
- Where no group admits, nothing changes, and `None` still means "not admitted". The local host has
  no admission by group, so it never answers `not_known`.
- The App and its jobs must run with the same approved environment. A job pinned to an older one,
  without `admit`, would still answer `None`.

**What a job should do with it:** skip that person and leave their access alone. That is safe. Access
held by someone who has left the group has no effect, because they cannot sign in, and the pin keeps
anybody else from using it, within the limits of 3.4. A job that removes access on `None` alone removes
nobody who can still sign in.

### 3.7 Refusals and audit

| Condition | Answer | Audit reason |
| --- | --- | --- |
| `groupNames` or `admit` without `token` verification | start refused | none |
| Malformed `groupNames` or `admit`, or a roster key with another person's prefix | start refused | none |
| `admit` without a stores binding | start refused | none |
| `Me` could not be read, or does not agree with the headers | `403 denied` | `unverified`, as today |
| Off the roster and in no admitting group | `403 denied` | `no_admitting_group` |
| The login is pinned to another user id, or the user id is on the roster under another login | `403 denied` | `mismatch`, as today |
| The pin could not be read or written | `403 denied` | `pin_unavailable` |
| With UMF tables: in an admitting group, and not added by the operator (SD-033) | `403 denied` | `not_added` |
| With UMF tables: added by the operator under another user id | `403 denied` | `mismatch` |

- The gate's answer stays uniform. The reason goes only to audit, at most ten times a minute each.
- **There is no separate reason for a failed group read.** One answer from `Me` holds both who the
  person is and their groups, and it is taken whole or not at all. `unverified` stays the reason for
  everyone, on the roster or off it.
- Where no group admits, a person off the roster is still `unknown`, and `Me` is not asked.

**An admission by a group writes one row, `identity:admitted`**, with the person as the actor and the
ids of the admitting groups they are in. It never has a name.

- It is required. Nothing else records why somebody who is in no approved document got in. If it
  cannot be written, they are refused.
- It is written once for each read of `Me` that admits, not for each request. That is about once a
  minute for a person who is active, for each of their tokens and each instance. A stream or turn that
  reads again adds one.
- A roster person has no such row. The approved environment is the record.

## 4. What it doesn't do

- Admission by group on the local host, and with UMF tables of anybody the operator has not added.
- Groups in a shared local sign-in, which SD-013
  ([#134](https://github.com/DocumentDrivenDX/batten/pull/134)) asks about.
- Groups that `Me` does not report. On the dev workspace `Me` reported an Entra group assigned to the
  workspace, and none of the person's Entra groups that are not assigned to it
  ([SD-028 section 8.1](SD-028-identity-directory-provider.md)). The account's `Me` reported a nested group
  made in Databricks as `indirect`. Whether the workspace's `Me` reports one once it is assigned is not known.
  Two nested groups made in Entra on 2026-12-18 did not appear anywhere in Databricks within 67 minutes: not
  in either `Me`, the transitive call or the account group listing, so in that time they could admit
  nobody. A new Entra group probably has to be added in Databricks and assigned to the workspace first;
  that was not tried. Whether its Entra nesting then shows is not known.
- Groups for jobs. A job can be told that the host does not know, and no more.
- Notifications to a person admitted by a group. The host takes an email address from the roster, so a
  send to them is refused as `recipient_refused`, as for anybody else off it. A chat message reaches
  them only if the operator lists their chat id. A send has no token of theirs, so the host could not
  tell whether they are still admitted.
- A list of who is admitted by a group. The host cannot read a group's members.
- Group names in governed data, egress or model calls. Those already run as the person.

## 5. Alternatives considered

- **Pass SCIM ids only.** Rules would carry ids that differ per workspace, and people can't type
  them.
- **Pass names only**, as first proposed. A stored group would then match locally and not on
  Databricks.
- **Use the mapped name as the group's id everywhere.** Entitlement rows already written with SCIM ids
  would stop matching, and a group nobody mapped would have no id.
- **The application reads `Me` itself**, as the first consumer's server does now. The worker can't make
  that call, and each application would repeat the token handling.
- **Write groups into the roster at deploy time.** They would be stale until the next deploy, and
  removal would not take effect.
- **Put the user id in the subject** of people admitted by a group. A reused login would then be
  harmless without a pin. But one person would have two subjects, one by roster and one by group, and
  rows written for one would miss the other.
- **Let a job ask the workspace as the service principal.** It would need the right to read every
  group, which SD-028 decided against for the directory.
- **Keep a person admitted until their turn or stream ends.** Leaving the group would then take effect
  up to 15 minutes late.

## 6. Slices

Slices 1 to 4 use a fake verifier and local PostgreSQL, and do not wait for the workspace run. Slices 2
to 4 do not need slice 1: admission, the pin and the second read use the ids the host already has. They are
built first, because the owner asked for admission.

1. **Groups for the worker.** `groupNames`, `attributes.groups` and receipts. Tests: a stored id
   matches on both hosts; a listed group also passes its name; an unlisted one passes its id alone;
   `workspace` passes display names; a batch actor gets an empty list; a failed read refuses; a
   retry after any group change is `invocation_conflict`.
2. **Admission by group (R11)**, with the pin, the audit row, the second read in `check` and
   `not_known`. They ship together, because admission without the pin or with today's `None` is unsafe.
   Until both parts of slice 3 are built, a release that declares agents refuses to start with `admit`,
   and until slice 4 one that declares `realtime`. Tests: a person in an admitting group and off the
   roster is admitted in `token` mode only; the roles come from the group alone; leaving it ends access
   within the window; another user id with a pinned login is refused, also after the first person left
   the roster; no audit row, no admission; a job never gets `None` for a person a group may admit, and
   its hook sees the code `not_known`, not `unavailable`; each refusal at start, with agents and with
   `realtime` among them.
3. **Agent turns and session streams.** The check in the agent policy, and in the authenticator on
   Databricks. **The policy check can be built first and alone**, on today's main, where it ends a turn and
   an in-process follower of a person the local host has revoked. Test for that: revoke a person who
   follows through `AgentRuntime.client` and runs a turn; both end at the next gate, and another person's
   go on. The HTTP stream already ends on the local host, and a test should keep it so. Tests with slice 2,
   with a short window: a turn and an HTTP stream of a person still in the group go past two windows; both
   end after the person leaves the group, and after the token is gone; a stream with no events ends at a
   heartbeat; each streamed event still has one row.
4. **Realtime channels on Databricks.** The same check in the realtime route. The fault on the local host
   is fixed (#182, #185). Tests with slice 2, with a short window: a person
   admitted by a group subscribes and is still connected after two windows; the stream ends with
   `revoked` after they leave the group, and after the token is gone; a person in no admitting group never
   subscribes.
5. **A workspace run** with `scripts/workspace_groups.py`, extended for the slices above. It needs a test
   group assigned to the workspace, and a second person (SD-028, question 7). The dev login can make
   account groups but cannot assign one to the workspace (SD-028 section 8.1), so somebody who may assign
   is needed. Its `--own-group` form covers part of it without making or assigning a group. It also answers what section 1 lists as not
   known.

The contracts change with the slice that builds each part: CONTRACT-001 (groups, admission),
CONTRACT-021 (`not_known`), CONTRACT-023 (the realtime recheck) and CONTRACT-033 (the policy check). The
jobs and hosting guides change with them.

## 7. Questions for the owner

Question 4 is answered. The slices are built by the recommendation of the others until the owner says
otherwise.

1. **Should the `workspace` form take a prefix, such as `app-`, so it reveals fewer groups?**
   Recommended: no. An operator who wants to reveal less has the list form. Add a prefix when an
   application with typed names asks for it.
2. **Should a person admitted by a group leave a lasting record?** Recommended: yes, the pin in 3.4,
   with the user id and the first and last admission and nothing else. Without it a reused login
   inherits access silently. SD-021's sweep
   ([#153](https://github.com/DocumentDrivenDX/batten/pull/153)) can use the last admission for people
   who have not come back. The cost is that the host keeps a login and an id until an operator removes
   them.
3. **Should `attributes` later carry anything else from `Me`, such as the display name?** Recommended:
   no, not until an application needs it. Each addition is personal data in every call, and another
   value that can change a receipt.
4. **Should a group admit people to a deployment that serves UMF tables?** *Answered on 2026-12-17: not
   yet. Answered again on 2026-12-18: only people the operator has added.* A person in an admitting group
   is let in only once the operator has added them with one small command, so their database role exists.
   Nobody is created from group membership. SD-031's spare roles are rejected. The shared database role with
   a signed person, paused then, was resumed on 2026-12-21 for installations that choose it
   ([SD-035](SD-035-a-person-added-while-the-host-runs.md)). The command is `tables-migrate --add-person` (SD-033, #204), and it
   adds roster people too.
5. **Should `context.person` get the new code `not_known`?** Recommended: yes. Answering `None` removes
   too much, and `unavailable` looks like an outage, so one such person would fail a whole run.
