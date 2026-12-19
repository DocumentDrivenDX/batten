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
    - id: CONTRACT-017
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

**Status**: Proposed, for the local host only. Nothing in it is built. Changing groups in Entra ID is
**parked** (section 8). It adds the write side to [SD-028](SD-028-identity-directory-provider.md). The contract
text is a proposed amendment in [CONTRACT-036](../contracts/CONTRACT-036-identity-directory.md). Batten is read
at `7a8ad0d4`, UMF at the pinned `umf-v0.10.21`, and the vendors' pages on 2026-12-17.

## 1. Why, and what is decided

The identity directory (SD-028) shows an application people and groups. It changes nothing. The owner
asked for the rest on 2026-12-17:

> Yes we might need those operations (manage groups and members) but they must be implemented using UMF
> actions against the actual identity store (Entra ID) not papered over. Outside Databricks the IAM
> provider implementation might be different (a database) and the actions might modify it directly.

The **identity store** is the system that decides who is in which group: Microsoft Entra ID for a company
that uses it, or a database table where there is no such service.

| Decided by the owner | What follows |
| --- | --- |
| A person is not asked to sign in to Entra | The only route found for changing Entra groups is gone. That part is parked |
| The design is for the local host | Its identity store is a table in its own database, and the actions change that table |
| UMF is to be asked for actions that declare an effect outside their database | Needed only when the Entra part is taken up. It is not asked before |
| An administrator does not admit people from inside the application, and does not manage the admitting group | These actions can never touch that group. Only the operator adds people |

**The design, in short:** four UMF actions create a group, delete a group, add a member and remove a member.
They run through the same host path as every other action. The operator names the groups they may change.

## 2. How Batten runs a UMF action today

A UMF action is a declared change: its inputs, who may call it, and what it does. Batten already has every
part this design needs:

| Part | Today | Where |
| --- | --- | --- |
| Who may call | The action's `authorization` names roles. An action without one is refused to everybody | CONTRACT-035 rule 7 |
| The call | `Host.invoke`: identity, role, resource entitlement, and only then the change | CONTRACT-001 |
| The audit | One required row before the change. If it cannot be written, nothing runs. A last row says how it ended. If that one cannot be written, the caller gets `uncertain` | CONTRACT-001 |
| The receipt | A row for each caller key, written in the same transaction as the change. The same key again returns the first answer and changes nothing | CONTRACT-911 in UMF, SD-006 |
| The application's own rule | A hook runs before the action and may refuse it | CONTRACT-003 |

## 3. The four actions

| Action | Inputs | Grant | Result |
| --- | --- | --- | --- |
| `directory-create-group` | `name` | `groups` | `{changed, group}`, where `group` is the new id |
| `directory-delete-group` | `group` | `groups` | `{changed}` |
| `directory-add-member` | `group`, `member` | `members` | `{changed}` |
| `directory-remove-member` | `group`, `member` | `members` | `{changed}` |

- `group` is a `GroupIdentity.id` and `member` a `UserIdentity.id`, as the read side returns them.
- `changed` is false when the store was already so: the person was in the group, or was not.
- A member is a person the store already has. Nobody is invited.
- Renaming, and adding many people at once, are left out. Nobody asked for them.

**The lists** stay as they are, with one addition: `GroupIdentity` gains `managed: bool | None`, so that a page
knows where to show the buttons. It is never a permission. The action decides again.

**Application code cannot write to the store.** `IdentityDirectory` gets no write method. A page calls the
action as it calls any operation.

**How they are declared.** Batten ships the four as a small UMF module. An application includes it and adds
only `authorization`. A release that lists its own operations (SD-012) lists the four there with their roles,
and the host serves them itself. Each action is bound to its work in one of UMF's two ways: a recipe, which is
a list of changes to the model's tables, or a handler, which is code the host supplies. Both work inside one
database transaction, which is what the local host has. So the change and the receipt commit together, and
UMF's action rules (`umf.actions.tx/2`) hold in full.

**There is no copy of membership.**

- The two tables of section 7 are the store. No other table says who is in a group, and a receipt names no
  member.
- **An installed UMF table set holds a copy today.** Its groups become PostgreSQL roles when the tables are
  installed, and stay as they were. A row rule that names a group would go on using the old members. So a
  release that may manage members **refuses to start** when a row rule of its tables names a group. SD-031
  (5.8) describes the check that finds one. Such an application uses access rows (CONTRACT-035) instead.

## 4. Who may do it

All four are needed. Each refuses when it has no answer:

| # | Check | Who decides |
| --- | --- | --- |
| 1 | The **application** may manage groups, or members | The operator, in the permission ledger |
| 2 | The **person** holds a role the action names | The release, and the roster or a group role |
| 3 | The **group** is one that may be managed (section 5) | The operator, in the approved environment |
| 4 | The **store** lets this person do it | The operator: `"directory": "manage"` on the person's entry, a third value beside `self` and `all` |

The application's grants extend the ones for reading:

```json
"directory": {"read": ["people", "groups", "members"], "manage": ["groups", "members"]}
```

`manage: groups` is `directory/manage/groups` in the ledger, for create and delete. `manage: members` is
`directory/manage/members`, for add and remove. Neither includes the other, or any read. Both have the risk
`credential`, which means two approvers and an end date, because they let people give others access.

**Never without a person.** A job is refused with `no_person`. An agent may not have one of the four as a
tool, and a release that lists one so refuses to start. Giving access should not start from a model's text.

## 5. Which groups

The operator names them in the approved environment:

```json
"managedGroups": {"groups": ["invoice-readers"], "created": true}
```

- `groups` lists existing groups by id. An id that the store does not have refuses the start.
- `created: true` allows creating groups, and managing the ones made that way. The store marks such a group when
  it is created. The mark cannot be changed, and the group's name does not matter.
- A release that declares `manage` refuses to start without `managedGroups`.

**The admitting group is excluded.** It is the group whose members may use the application. [SD-022](SD-022-a-persons-groups-on-the-databricks-host.md)
marks it with `"admit": true` in
`groupRoles`. **Every group in `groupRoles` is protected**, with `admit` or without, because its members get
roles that the operator approved. If one is also listed here, the host refuses to start. If `groupRoles` names
a group that the store does not have, it refuses too, so that a mistyped name cannot switch the protection off.
On the local host a group cannot be inside another, so nobody is admitted through an inner group.

**Where this meets admission and database roles:**

| Question | Answered by |
| --- | --- |
| Who is in a group? | The identity store. These actions change it |
| Who may use the application? | The roster, and later the admitting group (SD-022). These actions change neither |
| What may a group's members do? | Entitlement rows for the group, and the application's own rules |
| Which PostgreSQL role do a person's requests use? | SD-031, which is on hold. Not designed here |

Becoming a member of a managed group admits nobody and gives no database role.

## 6. Outcomes, bounds and audit

| Status and code | When |
| --- | --- |
| `succeeded` | Changed, or already so |
| `denied`, `permission_denied` | No ledger grant, or the person may not manage the directory |
| `denied`, `no_person` | The caller is a job or a service |
| `denied`, `group_not_managed` | The group is not named, is protected, or does not exist. One code for all three, so that nobody can probe for the admitting group |
| `precondition_failed`, `name_taken`, `not_empty`, `unknown_member` | The name is in use; the group still has members; the store does not have the person |
| `invalid`, `invalid_request` | A bad id or name |
| `unavailable`, `limit_reached` | Too many changes. Try later |
| `unavailable`, `unavailable` | The database did not answer, and nothing was changed |
| `uncertain` | The answer was lost. Send the same key again to learn it |

| Bound | Value |
| --- | --- |
| One action | One change to one group and at most one person |
| Changes by one person | 30 in 10 minutes |
| A name | 1 to 64 printable characters, without `"` or `\` |
| An id | 1 to 128 printable characters, so that it fits in an audit row |
| A delete | Only a group with no members |

They are chosen, not measured. **What counts toward the 30** is each call that has a receipt:

| Counts | Does not count |
| --- | --- |
| A change, and a call that found nothing to change | A call refused before the action starts: no grant, no role, a group that is not managed, a bad id |
| A call that ends as `name_taken`, `not_empty` or `unknown_member`. UMF keeps a receipt for these (CONTRACT-911 in UMF) | The same key sent again |

Refused calls are still in the audit record.

**Audit.** The rows are the host's own for the action. They name the person who acted, the action, the `group`
and the `member`, as ids. Refusals are recorded too. The read side leaves out every id, because there the
record would show whom somebody looked up. Here it must show who was given access to what, and by whom.

For a create, the rows have the name, and the last one has the new group's id. **That name is free text.** The
host adds no person's name or login, but somebody can type one, and the record then has it. The page should
say that the name is recorded.

## 7. The providers and one suite

| Provider | The store |
| --- | --- |
| `batten.directory.memory`, extended | The fixture, for tests |
| The local host | Two tables in its PostgreSQL: groups, and who is in them |

**The local host.** Its groups come from `memberships`, or from fixture actors, read at each start. With
`manage` declared, those fill the tables once, when the data directory is new. After that the tables are the
store. Everything on that host that asks for a person's groups reads them: entitlements, the directory, and
`user.groups` in a worker's rules. Without `manage`, nothing changes.

**The Databricks hosts** refuse a release that declares `manage`, at start.

**The conformance suite** merged in #173 is extended and not replaced, with the same people, groups and `kit`
fixture. Both providers must show:

| Area | What |
| --- | --- |
| The change is real | After each action the read side of the same provider agrees, from both directions |
| Doing it twice | The same key returns the first answer and changes nothing. The same key with other inputs is refused. Another key for a change already made gives `changed: false`. An old key does not add back a person who was removed |
| Which groups | A group not named, a protected one, and one that does not exist get the same code. An unknown id in `groupRoles` or `managedGroups` refuses the start |
| Grants | Each action needs its one grant. A revoked grant stops the next call |
| The person | Without the role, or without `"directory": "manage"`, they are refused. A job gets `no_person` |
| Bounds | The 31st change, a name or id out of bounds, and a group with members are refused |
| Audit | Each change and refusal has its rows, with the ids. If the first row cannot be written, nothing changes. If the last cannot, the caller gets `uncertain` |

## 8. Parked: changing groups in Entra

**Why.** Changing a group in Entra needs somebody who is allowed to. A Databricks App has no credential that
Entra is documented to accept. The only route found was that each person signs in to Entra as well, and the owner
declined that. There may be a safe alternative: an Entra administrator grants the application's own registration
a limited permission. Whether that can work for a Databricks App is not verified. **Until then, somebody changes
the group in Entra itself**, which works today with no code.

**What the documentation says**, so that nobody has to look again:

- **Entra is the source of truth** for a group that comes from it. With automatic identity management
  (Databricks reads Entra by itself), a change on the Databricks side is
  [refused](https://docs.databricks.com/api/iam/v2/create-direct-group-member-proxy). With SCIM provisioning (Entra
  pushes groups to Databricks) it is refused in the console by default, or can be
  [overridden later](https://learn.microsoft.com/en-us/azure/databricks/admin/users-groups/manage-groups).
- **The calls** are Microsoft Graph's, which is Entra's API:

  | Change | Call | Least permission |
  | --- | --- | --- |
  | [Add](https://learn.microsoft.com/en-us/graph/api/group-post-members) or [remove](https://learn.microsoft.com/en-us/graph/api/group-delete-members) a member | `POST /groups/{id}/members/$ref`, `DELETE /groups/{id}/members/{id}/$ref` | `GroupMember.ReadWrite.All` |
  | Create or delete a group | `POST /groups`, `DELETE /groups/{id}` | `Group.ReadWrite.All` |
  | Read which groups [contain a group](https://learn.microsoft.com/en-us/graph/api/group-list-transitivememberof) | `GET /groups/{id}/transitiveMemberOf` | `GroupMember.ReadBasic.All`. `GroupMember.ReadWrite.All` is not in the documented list |

  An Entra administrator must consent. When an application acts as a person, that person must also own the group
  or hold a fitting role. When it acts as itself, there is no such second check. A group that can hold an Entra
  administrator role (**role-assignable**) needs a much stronger permission, and would be refused.
- **Nesting can be hidden from either side.** The Databricks API can put an Entra group inside a group that only
  Databricks knows, and Entra does not see it. Databricks in turn
  [leaves out](https://docs.databricks.com/api/iam/v2/list-transitive-parent-groups-proxy) outer groups that were
  not added to it. If such an outer group is the admitting one, adding a person to the inner group admits them.
  So both sides must be asked before each change, and an id that cannot be found must refuse. The simplest safe
  rule is to refuse a group that is inside any other group.
- **Reading the outer groups has a trap.** A page holds 100 by default. `$top` raises it to 999, but is documented
  to work only as an "advanced query", which reads an index that may be behind.
- **A group has two names.** `displayName` is not documented as unique, and an owner can change it. `uniqueName`
  can be [set only while it is empty](https://learn.microsoft.com/en-us/graph/api/group-update) and never changes
  after that. A rule such as "groups with our prefix" must use `uniqueName`. It also needs a way from the
  Databricks id to the Entra id, which Databricks holds as `external_id` and warns may change.
- **`PATCH /groups(uniqueName='…')` with `create-if-missing` does not only create.** If the group exists, it
  [updates it and answers 204](https://learn.microsoft.com/en-us/graph/api/group-upsert).
- **A removal may take up to about 40 minutes** to reach Databricks, by its
  [refresh rules](https://learn.microsoft.com/en-us/azure/databricks/admin/users-groups/automatic-identity-management/),
  and Batten keeps a person's groups for 60 seconds more. A `deny` row (CONTRACT-035) is the way to shut
  somebody out at once.

**What else it would need:**

- **UMF.** An action's effects and its receipt must be in one store, and "cross-store effects refuse"
  (CONTRACT-900 in UMF). A handler gets a transaction, no "implicit credentials", and must be kept from the network
  (CONTRACT-901). So a handler must not be used to call Entra. UMF has rules for an outside effect, but only in a
  step of a workflow (`umf.workflow.external-effect/1`). The owner has agreed to ask for the same in an action.
- **The ledger.** If a person's token were ever sent to Graph, `egress/person/<audience>@<host>` (CONTRACT-017)
  would have to allow it too. An application acting as itself has no such key, and would need one.
- **A decision.** SD-028 decided against the application's own identity for reading the directory. Using it to
  change the directory would be a larger step.

## 9. What to answer before the Entra part is taken up

None of this had been observed when it was written. The first two decide whether there is a route at all.
On 2026-12-18 ([SD-028 section 8.1](SD-028-identity-directory-provider.md)) one thing was seen that bears
on 12: two new Entra groups got no Databricks id within 67 minutes. Question 14 is untouched. For 4, one
group's external id was found in Entra under the same name; whether automatic identity management is on was
not read, and no workspace administrator asked.

| # | Question | Why it matters |
| --- | --- | --- |
| 1 | Can a Databricks App's own identity hold a Microsoft Graph permission? Is there an object for it in Entra? If not, can an App use a separate registration in Entra without a secret that Batten has to keep? | The alternative in section 8 |
| 2 | Can such a permission be limited to named groups, for example by making the registration an owner of them? What does Graph answer for any other group? | "Limited" is what would make it safe |
| 3 | What are the issuer and the audience of the token an App forwards? Does Entra refuse to exchange it for a Graph token? | If Entra accepts it, a person could act as themselves with no second sign-in |
| 4 | Is automatic identity management on in this account? Does `GET /api/2.0/identity/groups/{id}`, asked by a workspace administrator for a group from Entra, give an `external_id`, and is it the group's object id in Entra? | The source of truth, and the two ids |
| 5 | What exactly does `POST /api/2.0/identity/groups/{id}/direct-members` answer for that group? | Confirms that Databricks refuses it |
| 6 | Put a group from Entra inside a group made in Databricks. Is it allowed? Does `GET /api/2.0/identity/principals/{id}/transitive-parent-groups` show the outer group at once? Do people of the inner group get the outer one in `Me`? | The nesting that Entra does not see |
| 7 | Can an App's own identity, with no administrator right, make the calls in 4 and 6? Is the answer complete? | Who can look at the Databricks side |
| 8 | With `GroupMember.ReadWrite.All` alone, does `transitiveMemberOf` work, or is `GroupMember.ReadBasic.All` needed too? | Which permissions to ask for |
| 9 | Does that call return every outer group, also one the caller may not see and one with hidden members? Is `$top` refused without `ConsistencyLevel: eventual`? How far behind is the index? | An outer group left out silently could admit people |
| 10 | What does Graph answer for a role-assignable group, for a member who is already there, and for one who is not? Can the caller read `isAssignableToRole`? | Refusing before the change, and `changed: false` |
| 11 | Does `PATCH /groups(uniqueName='…')` with `create-if-missing`, sent twice at once and again later, make one group? What does it change on a group that exists? | Repeating a create after a lost answer |
| 12 | How does a new Entra group get a Databricks id, and who may cause that? | An application can use a group only with that id |
| 13 | Is a person's login in Databricks always their user principal name in Entra, also for guests and in the same letter case? Is their `external_id` their Entra object id? | Adding the right person |
| 14 | After an add and after a removal in Entra, how long is it until `Me` shows it? | What the page may tell people |
| 15 | Can an App reach `graph.microsoft.com` and `login.microsoftonline.com`? | Whether it can work at all |

## 10. Alternatives considered

- **Write methods on `IdentityDirectory`.** Any hook could then change a group in the middle of something
  else, with no action declared, no role of its own and no receipt.
- **Batten's own groups on Databricks, beside Entra's.** This is a copy that would diverge. The owner ruled it
  out.
- **Change the Databricks side of an Entra group.** Refused, or undone later.
- **Build the Entra part now with a handler.** The declaration would promise what the host does not do.

## 11. Slices

Each is one pull request.

1. **The contract, the four actions and the fixture provider**: the UMF module, the `manage` grants,
   `managedGroups`, the refusals at start and the extended suite. The slice first checks which of the four
   UMF's compiler takes as a recipe, and whether it takes a handler for the rest. Done when the fixture
   provider passes the whole suite.
2. **The local host**: the two tables, the receipt in the same transaction, and every reader of groups on the
   tables. Done when a person added by the action gets an entitlement at their next call, and loses it after
   the removal.

## 12. Questions for the owner

1. **Should every group in `groupRoles` be protected, or only the admitting one?** Recommended: every one.
   Otherwise someone who may manage members could give themselves a role that the operator approved for others.
2. **Is `credential` the right risk, with two approvers?** Recommended: yes, for both grants.
3. **May a group that still has members be deleted?** Recommended: no. Removing the members first leaves a
   row for each person who lost access.
4. **Are the bounds in section 6 right?** Recommended: start there. 30 changes in 10 minutes is enough for a
   person at a page, and stops a script early.
