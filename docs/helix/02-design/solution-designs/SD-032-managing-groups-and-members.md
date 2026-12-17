---
ddx:
  id: SD-032
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: SD-028
      kind: informed_by
    - id: CONTRACT-036
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: SD-006
      kind: informed_by
    - id: SD-012
      kind: informed_by
    - id: SD-031
      kind: informed_by
    - id: batten.databricks-remaining-work
      kind: informed_by
---

# SD-032: Managing groups and their members, in the real identity store

**Status**: Proposed. Nothing in it is built, and none of the changes it describes was tried on a
workspace. It adds the write side to [SD-028](SD-028-identity-directory-provider.md). The contract text is
a proposed amendment in [CONTRACT-036](../contracts/CONTRACT-036-identity-directory.md). Batten is read at
`7a8ad0d4`, UMF at the pinned `umf-v0.10.21`, and the vendors' pages on 2026-12-17.

## 1. Why

The identity directory (SD-028) shows an application people and groups. It changes nothing. The owner
asked for the rest on 2026-12-17:

> Yes we might need those operations (manage groups and members) but they must be implemented using UMF
> actions against the actual identity store (Entra ID) not papered over. Outside Databricks the IAM
> provider implementation might be different (a database) and the actions might modify it directly.

The **identity store** is the system that decides who is in which group. Here it is Microsoft Entra ID,
or a database table where there is no such service.

**The recommendation, in short:**

- Four actions: create a group, delete a group, add a member, remove a member. They are UMF actions, and
  run through the same host path as every other action. Application code gets no second way to do it.
- On Databricks the change is made in Entra ID, through Microsoft Graph (Entra's own API), as the
  signed-in person. It is not made on the Databricks side, which does not own those groups.
- On the local host the change is made in the table that is the identity store there.
- The operator names the groups that may be changed. The group that admits people to the application can
  never be one of them.

**Two things stand in the way on Databricks**, and neither is in Batten. A Databricks App has no
credential that Entra accepts (section 3.3), so a person would have to sign in to Entra once. And UMF has
no way yet to say that an action's effect is outside the application's database (section 4.2). Questions 1
and 2 put them to the owner.

## 2. How Batten runs a UMF action today

A UMF action is a declared change: its inputs, who may call it, and what it does. Batten already has every
part this design needs:

| Part | Today | Where |
| --- | --- | --- |
| Who may call | The action's `authorization` names roles. An action without one is refused to everybody | `action_grants`, CONTRACT-035 rule 7 |
| The call | `Host.invoke`: identity, role, resource entitlement, and only then the provider. Identity is checked again after it | CONTRACT-001 |
| The audit | One required row, `started`, before the provider is asked. If it cannot be written, nothing runs. A last row says how it ended. If that one cannot be written, the caller gets `uncertain` | CONTRACT-001 |
| What a row says | Up to 8 inputs the application names are copied to each row of the call (`Operation.attributes`) | CONTRACT-001 |
| The receipt | A row per caller key, written in the same transaction as the change. The same key again returns the first answer and changes nothing | CONTRACT-911 in UMF, SD-006 |
| The application's own rule | A hook runs before the action and may refuse it | CONTRACT-003 |

The receipt is the part that does not carry over by itself. It is safe because the change and the receipt
are in one database. Entra cannot hold our receipt, and our database cannot hold Entra's change.

## 3. What the vendors document

Everything in this section is from public documentation. One thing was also observed: which scopes an App
is refused (3.3). Section 9 lists what to check.

### 3.1 Who owns a group

Databricks shows a **source** for each group
([Groups](https://docs.databricks.com/aws/en/admin/users-groups/groups)). It decides where a change
belongs:

| The group | Source of truth | A change made on the Databricks side |
| --- | --- | --- |
| **From Entra, through automatic identity management** (Databricks reads Entra by itself; on by default for Azure accounts created after 2025-08-01) | Entra. Databricks calls it the "source of record" | Refused. The members "come from your identity provider and can't be changed in Databricks" ([direct members API](https://docs.databricks.com/api/iam/v2/create-direct-group-member-proxy)) |
| **From Entra, through SCIM provisioning** (Entra pushes groups to Databricks with the standard SCIM API) | Entra | By default the console refuses it. An account administrator can switch that off. What Entra holds "can override" the change later ([Manage groups](https://learn.microsoft.com/en-us/azure/databricks/admin/users-groups/manage-groups), [SCIM](https://docs.databricks.com/aws/en/admin/users-groups/scim/)) |
| **Created in the Databricks account** | Databricks. Entra does not know the group | It is the real change |
| **Workspace-local** (an old kind, one workspace only) | That workspace | It is the real change. Databricks advises against these groups |
| **System** (`admins`, `users`, `account users`) | Databricks | Not ours to change |

So for a group from Entra, **only Entra can be changed**. Writing the Databricks side would be refused, or
be accepted and undone later. The second is the papering over that the owner ruled out.

### 3.2 Which call changes membership, and with what permission

**In Entra**, through [Microsoft Graph](https://learn.microsoft.com/en-us/graph/api/group-post-members):

| Change | Call | Permission of the application that calls for a person |
| --- | --- | --- |
| Add a member | `POST /groups/{id}/members/$ref` | `GroupMember.ReadWrite.All` |
| Remove a member | `DELETE /groups/{id}/members/{id}/$ref` | `GroupMember.ReadWrite.All` |
| Create a group | `POST /groups`, or `PATCH /groups(uniqueName='…')` which creates it only if it is missing | `Group.ReadWrite.All` |
| Delete a group | `DELETE /groups/{id}`. It can be restored for 30 days | `Group.ReadWrite.All` |

- These are **delegated** permissions: the application acts as the signed-in person, and can do only what
  both may do. An Entra administrator has to consent to each.
- For membership, the person must also own the group or hold a fitting Entra role, such as Groups
  Administrator. **Owning the group is enough.** So somebody can manage one group and no other.
- Both permissions also exist without a person ("application" permissions). Then they reach nearly every
  group of the company. Section 5 refuses that.
- Entra refuses some groups whoever asks: one whose members come from a rule (a dynamic group), and one
  that is synchronized from a directory on the company's own premises.

**In Databricks**, for a group that the account owns: `POST` and `DELETE` on
`/api/2.0/identity/groups/{id}/direct-members`, or the Account Groups SCIM API at
`/api/2.0/account/scim/v2/Groups/{id}`. The caller needs the **Manage** permission on that group (a public
preview), which account administrators have on every group and workspace administrators on those they
create. The older workspace SCIM API cannot change membership where the workspace takes its identities
from the account, as most do.

### 3.3 What a Databricks App can be given

| Identity | Databricks groups | Entra groups |
| --- | --- | --- |
| **The person's forwarded token** | The calls above need the scope `identity` (or `scim`). Neither is in the list of scopes an App may ask for ([Apps authorization](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/auth)). An earlier check on the dev workspace agrees: Apps refused `scim`, `identity` and `all-apis` | No documented way. The token is for the workspace. Entra trades a token for a Graph one only when the token was issued for the application that asks ([on-behalf-of](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-on-behalf-of-flow)) |
| **The App's own identity** | It could be given Manage on a group. It would then act as the application and not as a person | Databricks creates this identity, and it cannot be replaced. The Entra documentation gives Graph permissions to identities registered in Entra. That the App's is not one is our reading, not a statement we found |
| **The person, signed in to Entra separately** | Not needed | Works, with the permissions in 3.2. Batten has no such sign-in. SD-021 ([#153](https://github.com/DocumentDrivenDX/batten/pull/153), open) designs one: a person connects their own account at another service |

**Only the last row lets a person change an Entra group as themselves.**

### 3.4 How long a change takes to count

Databricks refreshes a person's groups from Entra at a browser sign-in. For other activity it depends on
the last refresh: under 10 minutes ago, none; from 10 to 40 minutes, one in the background, so that
request may still use the old groups; over 40 minutes, one before the request is answered
([documentation](https://learn.microsoft.com/en-us/azure/databricks/admin/users-groups/automatic-identity-management/)).
Batten then keeps a person's groups for up to 60 seconds.

**So removing somebody from a group may take 40 minutes or more to have an effect.** An application must
not use it to shut a person out at once. A `deny` row for that person (CONTRACT-035) acts on the next
check, and is the way to do that.

## 4. The four actions

### 4.1 What they are

| Action | Inputs | Grant | Result |
| --- | --- | --- | --- |
| `directory-create-group` | `name` | `groups` | `{changed, group}`, where `group` is the new id |
| `directory-delete-group` | `group` | `groups` | `{changed}` |
| `directory-add-member` | `group`, `member` | `members` | `{changed}` |
| `directory-remove-member` | `group`, `member` | `members` | `{changed}` |

- `group` is a `GroupIdentity.id` and `member` a `UserIdentity.id`, as the read side returns them.
- `changed` is false when the store was already so: the person was in the group, or was not.
- A member is a person the store already has. Groups and services cannot be added, and nobody is invited.
- `remove` ends direct membership. A person may still belong through another group.
- **Renaming, changing owners and adding many people at once are left out.** Nobody asked for them.

**The lists.** The read side stays as it is, with one addition. `GroupIdentity` gains
`managed: bool | None`: whether these actions may touch the group, so that a page knows where to show the
buttons. It is never a permission. The action decides again.

**Application code cannot call the store.** `IdentityDirectory` gets no write method. A page calls the
action as it calls any operation. A hook around the action can refuse it, for example when people may not
add themselves. A prepared release therefore needs no TypeScript hook for this.

### 4.2 How they are declared and run

Batten ships the four declarations as a small UMF module. An application includes it and adds only
`authorization`, the roles that may call each. Without it, the action is refused to everybody, as today. A
release that lists its own operations (SD-012) lists the four there with their roles, and the host serves
them itself.

Each has a **handler** binding. That is UMF's form for an action whose work is done by code the host
supplies and not by a list of table changes. The declaration is the same on every host. The host chooses
who does the work:

| | Where the store is a database | Where the store is Entra |
| --- | --- | --- |
| The change and the receipt | In one transaction | In two places |
| What the host promises | UMF's action rules in full (`umf.actions.tx/2`) | Not that. The steps below |

UMF says an action's effects and its receipt are in **one store**, and that effects across stores are
refused. For Entra we cannot meet that, and the host must not claim it. UMF has rules for an effect outside
the database, in its workflows (`umf.workflow.external-effect/1`). This design follows them:

1. Before the store is asked, the host writes a receipt row that says "sending".
2. It sends the change once, and records how it ended.
3. If the answer was lost, the action is `uncertain` and the row stays at "sending".
4. The same key again **looks before it sends**. If the store is already as asked, that is recorded. Only
   if it is not, the change is sent again.

Today only a workflow step may declare such an effect, and an action may not. Question 2 is to ask UMF for
it. Batten has asked UMF for an action feature before, and got it (SD-006, section 11).

**The receipt is not a copy of membership.** It is one row in the stores schema: the key, a digest of the
inputs, who called, which action, how it ended, and the id of a created group. It names no member. Nothing
reads it to learn who is in a group. Like other receipts it is kept for one day, and a call older than that
is refused, so an old retry cannot add somebody again.

### 4.3 No copy of membership anywhere

- Nothing in Batten's tables says who is in which group, except where that table is the store.
- The host's 60-second memory of a person's own groups (CONTRACT-001) is not a table and does not change.
- **An installed UMF table set already holds such a copy.** Its groups become PostgreSQL roles when the
  tables are installed, and stay as they were. A row rule that names a group would go on using the old
  members. So a release that may manage members **refuses to start** when a row rule of its tables names a
  group. SD-031 (5.8) describes the check that finds one. Such an application uses access rows
  (CONTRACT-035) instead.

## 5. Who may do it

Four checks, all needed. Each refuses when it has no answer:

| # | Check | Who decides | If absent |
| --- | --- | --- | --- |
| 1 | The **application** may manage groups, or members | The operator, in the permission ledger | Refused |
| 2 | The **person** holds a role the action names | The release, and the roster or a group role | Refused |
| 3 | The **group** is one that may be managed (section 6) | The operator, in the approved environment | Refused |
| 4 | The **store** lets this person do it | Entra, or the local `directory` setting | Refused |

**The application's grants** extend the ones for reading:

```json
"directory": {"read": ["people", "groups", "members"], "manage": ["groups", "members"]}
```

| Declared | Ledger key | Covers |
| --- | --- | --- |
| `manage: groups` | `directory/manage/groups` | Create and delete a group |
| `manage: members` | `directory/manage/members` | Add and remove a member |

- Neither includes the other, or any read. They need different permissions in Entra too, so an operator
  who allows only `members` can give the smaller one.
- Both have the risk `credential`: two approvers and an end date. The host acts as the person in a system
  that the whole company uses.

**The person's own credential, and no other.** On Databricks it is the person's own Entra sign-in. There is
no fallback to the App's identity or to an application permission, and no setting that adds one. This is the
rule of SD-028, section 4. On the local host there is no credential. A person needs `"directory": "manage"`
on their entry, which is a third value beside `self` and `all`.

**Never without a person.** A job is refused with `no_person`. An agent may not have one of the four as a
tool, and a release that lists one so refuses to start. Giving access should not start from a model's text.

## 6. Which groups

### 6.1 The operator names them

In the approved environment:

```json
"managedGroups": {
  "groups": [{"group": "1234567890", "store": "00000000-0000-4000-8000-000000000001"}],
  "createPrefix": "approval-"
}
```

- `group` is the id the host gets for a member, and `store` the group's id in Entra. They are two ids for
  one group. The App cannot look one up from the other, so the operator gives both. Where the store has one
  id, `store` is left out.
- `createPrefix` is needed to create groups. A new group's name must begin with it. A group whose name in
  the store begins with it may be managed too. The operator picks a prefix that no other group uses.
- A release that declares `manage` refuses to start without `managedGroups`.

**The operator should list only groups made for this application.** An Entra group may also open a mailbox,
a file share or another application. Batten cannot see that, and a new member gets all of it.

### 6.2 The admitting group is excluded

Already decided by the owner:

- An administrator of an application does not admit people from inside it.
- They do not manage the group that admits people to it. Only the operator adds people.

(The first agrees with the answer SD-031 recommends to its question 2. The second is the other answer to
its question 6.)

The **admitting group** is the one SD-022 ([#155](https://github.com/DocumentDrivenDX/batten/pull/155),
open) marks with `"admit": true` in `groupRoles`. These groups are **protected**. No action touches them:

1. every group in `groupRoles`, with `admit` or without, because its members get application roles that the
   operator approved;
2. **every group inside one of those, at any depth.** Its members belong to the outer group too. Adding a
   person to an inner group would admit them without touching the admitting group itself;
3. the store's system groups.

How it is kept:

- **At start**: a group that is both listed and in `groupRoles` refuses the start. So does a `groupRoles`
  entry without its `store` id, where the store has another id.
- **At each change**: the host asks the store which groups contain this one, directly or not. If a
  protected one is among them, the change is refused. If the store cannot say, it is refused too.
- A protected group wins over the list and the prefix.

**What this does not cover.** Someone with rights in Entra can put a managed group inside the admitting
group just after the check. They could also add people to the admitting group directly, so they gain
nothing by it.

### 6.3 Where this meets admission and database roles

| Question | Answered by |
| --- | --- |
| Who is in a group? | The identity store. These actions change it |
| Who may use the application? | The roster, and later the admitting group (SD-022). These actions change neither |
| What may a group's members do? | Entitlement rows for the group, and the application's own rules |
| Which PostgreSQL role do a person's requests use? | SD-031, which is on hold. Not designed here |

The two meet at one point only. A person who becomes a member of a managed group is not admitted by it and
is given no database role by it. If they are already admitted, they keep the role they have. If not, the
membership waits without effect.

## 7. Outcomes, bounds and audit

### 7.1 Outcomes

They use the statuses every action has:

| Status and code | When |
| --- | --- |
| `succeeded` | The store accepted the change, or was already so |
| `denied`, `permission_denied` | No ledger grant, or the store refused the person |
| `denied`, `sign_in_needed` | The person has not connected their Entra account, or it has ended |
| `denied`, `no_person` | The caller is a job or a service |
| `denied`, `group_not_managed` | The group is not listed, is protected, or does not exist. One code for all three, so that nobody can probe for the admitting group |
| `precondition_failed`, `kept_elsewhere` | A rule or an on-premises directory decides this group's members |
| `precondition_failed`, `name_taken`, `not_empty`, `unknown_member` | As named. A group that still has members is not deleted |
| `invalid`, `invalid_request` | A bad id or name |
| `unavailable`, `limit_reached` | Too many changes. Try later |
| `unavailable`, `unavailable` | The store did not answer, and nothing was changed |
| `uncertain` | The answer was lost. It may have happened. Send the same key again |

### 7.2 Bounds

| Bound | Value |
| --- | --- |
| One action | One change to one group and at most one person |
| Changes by one person | 30 in 10 minutes, counted from the receipts |
| Requests to the store in one action | 6, within 10 seconds together |
| One answer from the store | 1 MiB |
| A group's outer groups | 999, in one page. More is refused |
| A name | 2 to 64 printable characters with the prefix, without `"` or `\` |
| An id | 1 to 128 printable characters, so that it fits in an audit row |
| A delete | Only a group with no members |

They are chosen, not measured.

### 7.3 Audit

An action has the host's one required row before the change, and one that says how it ended. There is no
second set of rows.

- They name the person who acted, the action, the `group` and the `member`, as ids. For a create they have
  the name, and the last row has the new group's id.
- They never have a person's name or login, beyond the actor's own subject.
- Refusals are recorded too.

This differs from the read side, which leaves out every id. There the record would show whom somebody
looked up. Here it must show who was given access to what, and by whom. Entra's own log also names the
person, because the change is made as them.

## 8. The providers and one suite

| Provider | The store | State |
| --- | --- | --- |
| `batten.directory.memory`, extended | The fixture, for tests | Proposed |
| The local host | Two tables in its PostgreSQL: groups, and who is in them | Proposed |
| `batten.directory.entra`, for the Databricks hosts | Entra, through Microsoft Graph | Proposed. Waits for section 9 |

**The local host.** Its groups come from `memberships`, or from fixture actors, read at each start. With
`manage` declared, those fill the tables once, when the data directory is new. After that the tables are the
store. Everything on that host that asks for a person's groups reads them: entitlements, the directory, and
`user.groups` in a worker's rules. Without `manage`, nothing changes.

**A group kept only in Databricks** is refused as `group_not_managed`. The App cannot change it as the
person (3.3), and changing it as the application is what SD-028 decided against. Question 3 asks about it.

**The conformance suite.** The suite merged in #173 is extended and not replaced. The same people and
groups and the same `kit` fixture serve both sides. A kit gains a list of managed groups, a protected group,
and a group inside the protected one. The Entra provider runs against a fake Graph, written from the answers
to section 9. Each of the three must show:

| Area | What |
| --- | --- |
| The change is real | After each action the read side of the same provider agrees, from both directions. Nothing in Batten's own tables changes but the receipt |
| Doing it twice | The same key returns the first answer and sends nothing. The same key with other inputs is refused. Another key for a change already made gives `changed: false` |
| A lost answer | The action is `uncertain`. The same key then looks first. It never makes two groups. A person removed in between is not added by an old key |
| Which groups | An unlisted group, the admitting one, one inside it at two levels, and one that does not exist are all refused with the same code, and nothing is sent to change them. A failed look at the outer groups refuses |
| Grants | Each action needs its one grant. With `members` alone no group is made. A revoked grant stops the next call |
| The person | Without the role they are refused before the store is asked. Without the store's right the answer is `permission_denied`. Two people at once each act as themselves. A job gets `no_person` |
| Bounds | The 31st change, a name or id out of bounds, and a group with members are refused |
| Audit | Each change and refusal has its rows, with the ids and no name or login. If the first row cannot be written, nothing is sent. If the last cannot, the caller gets `uncertain` |

The Entra provider has tests of its own: the token goes only to Graph's host, over HTTPS and with no
redirect followed. The token is in no error, log or row. A removal always ends in `/$ref`: without it, Graph
deletes the person instead of the membership when the application has that right.

## 9. What to check before the Entra provider is built

None of this has been observed. Check 1 to 8 before slice 4, and 9 and 10 before slice 5. They need
fabricated groups, somebody who owns one of them and is not an administrator, and an Entra administrator to
register an application and give consent.

| # | Question | Why it matters |
| --- | --- | --- |
| 1 | What are the issuer and the audience of the token an App forwards? Does Entra refuse it as the assertion in an on-behalf-of request? | If Entra accepts it, no second sign-in is needed |
| 2 | Is automatic identity management on in this account? For a group from Entra, does `GET /api/2.0/identity/groups/{id}`, asked by a workspace administrator, give an `external_id`, and is it the group's object id in Entra? | The source of truth, and the two ids in 6.1 |
| 3 | What exactly does `POST /api/2.0/identity/groups/{id}/direct-members` answer for that group? | Confirms that the Databricks side refuses it |
| 4 | Can a person who owns a group, and has no Entra role, add and remove a member with `GroupMember.ReadWrite.All` alone? What do they get for a group they do not own? | Check 4 of section 5 |
| 5 | Does `GET /groups/{id}/transitiveMemberOf`, asked by that person, list every outer group, also one they may not see? | If one can be left out silently, 6.2 is not safe. The provider then needs another way |
| 6 | After an add and after a removal in Entra, how long is it until `Me`, asked with the forwarded token, shows it? | What the page may tell people (3.4) |
| 7 | Is a person's login in Databricks always their user principal name in Entra, also for guests and in the same letter case? Is their `external_id` their Entra object id? | Adding the right person |
| 8 | Can an App reach `graph.microsoft.com` and `login.microsoftonline.com`? What does Graph answer for a member who is already there, and for one who is not? | Whether it can work at all, and `changed: false` |
| 9 | How does a new Entra group get into Databricks, and who may do that? Which id does `Me` then give for it? | An application can give a new group access only with that id |
| 10 | Does a create with `uniqueName` and `create-if-missing`, sent twice, make one group? Is the person who creates it its owner? | A lost answer to a create |

## 10. Alternatives considered

- **Change the Databricks side of an Entra group.** Refused, or undone later (3.1).
- **The App's identity, or an application permission in Entra.** The first does not reach Entra. The second
  reaches nearly every group of the company, so a fault in one application could change them all. Entra's log
  would also name the application and not the person.
- **Write methods on `IdentityDirectory`.** Any hook could then change a group in the middle of something
  else, with no action declared, no role of its own and no receipt. That is a second mechanism.
- **Stage the change as a message, in the action's transaction, and send it later.** UMF's `emit/1` does this
  well. But whatever reads the message has no person and no token of theirs.
- **Batten's own groups, beside the store's.** This is a copy that would diverge.
- **Ask a person in Entra to make the change.** It works today with no code. It stays the answer until
  slice 4, and for the admitting group always.

## 11. Slices

Each is one pull request.

1. **The contract, the four actions and the fixture provider.** The UMF module, the `manage` grants,
   `managedGroups`, the refusals at start and the extended suite. The slice first checks that UMF's
   compiler takes the handler binding in a release. Done when the fixture provider passes the whole suite.
2. **The local host.** The two tables, the receipt in the same transaction, and every reader of groups on
   the tables. Done when a person added by the action gets an entitlement at their next call, and loses it
   after the removal.
3. **The checks of section 9**, run by people with the rights. The answers go into this record.
4. **Add and remove a member in Entra**, for listed groups, with the receipts in the stores schema. It needs
   slice 3, the Entra sign-in of question 1, and a read side on Databricks to pick people from
   (question 4).
5. **Create and delete a group in Entra.** It also needs checks 9 and 10. Until then `createPrefix` refuses
   the start on Databricks.

## 12. Questions for the owner

1. **May the host ask a person to sign in to Entra once, so that it can act as them there?** Recommended:
   yes. It is the only way found for a person to change an Entra group as themselves from a Databricks App.
   It changes SD-028's rule that the forwarded token is the only credential: there would be two, both the
   person's own. The cost is an application registered in Entra, an administrator's consent, and a token kept
   for each person who connects. SD-021 designs how that is kept. If the answer is no, the actions are built
   for the local host only, and Entra groups are changed in Entra.
2. **Should we ask UMF to let an action declare an effect outside its database?** Recommended: yes, with
   slice 1. Until UMF has it, the actions use a handler binding, and the host says that it does not promise
   the one-store rule on Entra.
3. **Should the actions also change groups that exist only in Databricks?** Recommended: no. The owner named
   Entra, and the App could do it only as itself. Ask again if a deployment has no Entra.
4. **Should the Entra sign-in also serve the reads on Databricks?** Recommended: decide after the check that
   is running with administrator rights. The forwarded token cannot read other people or groups, so today
   the Databricks hosts have no list to pick from. Graph would show each person what they may see there. It
   has the same problem of two ids for a group.
5. **Should every group in `groupRoles` be protected, or only the admitting one?** Recommended: every one.
   Otherwise someone who may manage members could give themselves an application role that the operator
   approved for others.
6. **Is `credential` the right risk, with two approvers?** Recommended: yes, for both grants.
7. **May a group that still has members be deleted?** Recommended: no. Removing the members first leaves a
   row for each person who lost access.
8. **Are the bounds in 7.2 right?** Recommended: start there. 30 changes in 10 minutes is enough for a person
   at a page, and stops a script early.
