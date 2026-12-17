---
ddx:
  id: CONTRACT-036
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: SD-028
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: SD-032
      kind: informed_by
  schemas:
    - id: batten.directory.settings
      version: "0.1.0"
      title: Identity directory requirement settings
      path: docs/helix/02-design/schemas/identity-directory.schema.json
      schemaFormat: json-schema
---

# CONTRACT-036: Identity directory

**Contract ID**: CONTRACT-036
**Type**: host capability, built in `batten.directory`
**Version**: 0.1.0; capability `batten.directory/1`
**Related**: [SD-028](../solution-designs/SD-028-identity-directory-provider.md) (the reasons),
[CONTRACT-027](CONTRACT-027-permission-requests.md) (grants),
[CONTRACT-035](CONTRACT-035-resource-entitlements.md) (access records)
**Status**: The port, the in-memory provider and the conformance suite are built and tested, and the
local host binds that provider. No Databricks provider exists, so the Databricks hosts refuse an
application that declares `directory`.

## Purpose

An application that manages access has to name people and groups: who is asking, who else there is,
and who is in which group. This port answers that as the person asking, and changes nothing.

## Scope and Boundaries

- **In scope:** reading the current person, other people and groups, as far as the directory shows
  them to the current person.
- **Out of scope:** creating or changing people, groups or membership; admitting anyone to a host;
  deciding access; keeping a copy of a directory.

## Normative Surface

`identity-directory.schema.json` owns the serialized settings shape. The settings are at
`settings.directory`, with the interface `{id: batten.directory, version: '1'}`:

```json
{"read": ["self", "people", "groups", "members"]}
```

### Client

A hook gets an `IdentityDirectory` from `context.directory()`. Its scope fixes who is asking, and no
method takes an actor or a credential.

| Call | Answer | Grant |
| --- | --- | --- |
| `get_current_user_identity()` | `UserIdentity` | `self` |
| `list_user_identities(*, limit, cursor)` | `Page[UserIdentity]` | `people` |
| `list_user_identities(*, group_id, limit, cursor)` | `Page[UserIdentity]`: the group's members | `members` |
| `find_user_identities(text, *, limit, cursor)` | `Page[UserIdentity]` | `people` |
| `get_user_by_id(id)` | `UserIdentity`, or `None` when nobody with that id is shown | `people` |
| `list_groups(*, limit, cursor)` | `Page[GroupIdentity]` | `groups` |
| `find_groups(text, *, limit, cursor)` | `Page[GroupIdentity]` | `groups` |
| `get_groups_by_user_id(id, *, limit, cursor)` | `Page[GroupIdentity]` | `self` for the caller's own id, otherwise `members` |

- `UserIdentity(id, subject, login, display_name, active)`. `subject` is what `Actor.subject` is, or
  would be, for that person on this host.
- `GroupIdentity(id, display_name)`. `id` is the id the host's identity provider reports for a member.
- A field that is `None` was not reported to the person asking.
- `Page(items, next_cursor, truncated)`. No cursor means the end. `truncated` means that the listing
  has more than the port reads.

### Rules

1. **As the person asking.** A provider shows a person only what its directory lets them see, and
   keeps nothing from one call for another. A batch or service actor is `no_person`.
2. **A result is never authority.** No check, decision or grant reads the directory. A `UserIdentity`
   is not an `Actor`.
3. **One grant for each call**, named for what it shows. None includes another. The ledger keys are
   `directory/read/self`, `directory/read/people`, `directory/read/groups` and
   `directory/read/members`, all of risk `data`, and each call asks again.
4. **A refusal is never an empty answer.** An empty page or `None` means that nothing was shown to the
   person asking, and never proves that there is nothing. An id that is absent and one that is hidden
   read the same.
5. **Access records** use `subject` for a person and `id` for a group. A person whose `subject` is
   `None` must not be given access.
6. **Never returned:** credentials, an email address other than the login, roles or entitlements,
   other profile fields, the number of matches, or the directory's raw answer.
7. **Audit.** Each call and each refusal is recorded as `directory:read:<grant>:<method>`, ending
   `ok items=<n> truncated=<true|false>` or with the error code. Apart from the asker as the frame's
   actor, no frame has the search text, or an id, subject, name or login.

### Bounds

| Bound | Value |
| --- | --- |
| `limit` | 1 to 100, default 50 |
| One listing, over all its pages | 1,000 entries, then `truncated` |
| One invocation | 10 calls that reach the directory, and 500 entries. A page is cut to what is left |
| One call | 5 seconds, and at most 3 requests to the directory |
| One answer to a remote provider | 1 MiB |
| Search text | 2 to 64 printable characters after trimming, without `"` or `\`. It matches anywhere in a display name or login, in any case, and is not a filter expression |
| An id | 1 to 256 printable characters |
| A cursor | 512 characters, for one method with the same arguments |

The client enforces all of these except the request count and the answer size, which each remote
provider must. A cursor is opaque and not signed. Each page is read as the person asking, so an edited
position only moves within what they can read.

### Providers

| Provider | State |
| --- | --- |
| `batten.directory.memory.MemoryIdentityDirectory` | Built. It answers from declared people and groups. Each person sees `self` (themselves and their own groups, the default) or `all` |
| Databricks | Not built. It waits for the workspace check in SD-028 section 8 |

The local host binds the in-memory provider, filled from what it already has:

| Directory field | `LocalApplication` | A prepared release |
| --- | --- | --- |
| `id`, `subject` and `login` | The key in `people` | The fixture actor's `id` |
| `display_name` | `profile.name` | The actor's `name` |
| `active` | `true`, and `false` once the host has revoked the person | The same |
| A group's `id` and `display_name` | The key in `memberships` | Each name in an actor's `groups` |
| What the person sees | `"directory": "self"` or `"all"` on the entry, `self` when absent | The same on the actor |

The `job_subject` is not a person there and is not listed. Any other value of `directory` refuses the
start. A prepared release may declare `directory`, but its TypeScript hooks cannot call it yet.

A host binds one with `DirectoryBindingConfig(backend, own_id)`. `own_id` gives the directory's id for
an actor without asking the directory. Without it, a person's question about their own groups needs
`members`.

## Error Semantics

| Condition | Error | Retry |
| --- | --- | --- |
| This kind of read is not declared | `not_declared` | No |
| The ledger, an ended scope or the directory refuses | `permission_denied` | No |
| The caller is not a person | `no_person` | No |
| A bad id, text, limit, cursor or declaration | `invalid_request` | No |
| The invocation has used up its reads | `limit_reached` | In a later invocation |
| The directory failed, was late, or answered out of shape | `unavailable` | Yes |
| A host without a directory, at start | `capability_unavailable` | No |
| The audit could not be written | `audit_unavailable` | Yes |

An error never carries a name, an id or the search text.

## Conformance

`tests/directory/test_directory_conformance.py` runs over every provider, built from the fabricated
people and groups in `tests/directory/directory_people.py`, and over the in-memory provider as the
local host fills it, from `people` and from fixture actors. It covers the calls, the values that
access records match on, paging and bounds, Find, a person without rights, grants and refusals, and
audit. A new provider adds its factory to the suite's `kit` fixture.

## Proposed amendment: managing groups and members

**Status**: Proposed with [SD-032](../solution-designs/SD-032-managing-groups-and-members.md). Design
only. Everything above is unchanged until this amendment is accepted. Then "creating or changing groups
or membership" leaves the list of what is out of scope. Creating or changing people stays in it.

### Declaration

`settings.directory` gains an optional `manage`, beside `read`:

```json
{"read": ["people", "groups", "members"], "manage": ["groups", "members"]}
```

The schema file gains it when it is built. A release that declares `manage` includes the UMF module with
these four actions, each with its own `authorization`:

| Action | Inputs | Grant | Result |
| --- | --- | --- | --- |
| `directory-create-group` | `name` | `groups` | `{changed, group}` |
| `directory-delete-group` | `group` | `groups` | `{changed}` |
| `directory-add-member` | `group`, `member` | `members` | `{changed}` |
| `directory-remove-member` | `group`, `member` | `members` | `{changed}` |

`group` is a `GroupIdentity.id` and `member` a `UserIdentity.id`. `changed` is false when the store was
already so. `GroupIdentity` gains `managed: bool | None`, which is for display and is never a permission.

### Rules

1. **Actions only.** The four run through `Host.invoke`, as every action does. `IdentityDirectory` has no
   method that writes.
2. **The real store.** A provider MUST make the change in the store that decides the membership. It MUST
   refuse a group whose members are decided elsewhere. It MUST NOT keep who is in a group in a table of
   Batten's, unless that table is the store.
3. **As the person.** The change is made with the credential of the person calling. There is no fallback to
   the application's. A batch or service actor is `no_person`, and an agent MUST NOT have one of the four as
   a tool.
4. **Deny by default.** The ledger MUST allow `directory/manage/groups` or `directory/manage/members`, both
   of risk `credential`. The person MUST hold a role the action names. The approved environment MUST name the
   group, by id or by the prefix for created ones. The store MUST allow the person. Each is asked at every
   call.
5. **Protected groups.** A group in `groupRoles`, a group inside one of those at any depth, and a system group
   of the store MUST NOT be changed, whatever else allows it. The provider asks the store for the groups that
   contain this one before each change, and refuses when it gets no complete answer.
6. **Receipts.** Each call has a key and an `issued_at`. Where the store is the application's database, the
   change and the receipt commit together. Anywhere else the host records that it is sending before it sends,
   and MUST NOT report the one-store guarantee of `umf.actions.tx/2`. A repeated key whose outcome is unknown
   looks at the store before it sends. A receipt holds no member.
7. **Audit.** The required first row and the last one are the host's own for the action. They carry `group` and
   `member` as ids, or the `name` for a create, and never a person's name or login. The last row of a create
   has the new group's id.
8. **Table rules that name a group.** A release that declares `manage: members` is refused at start when a
   row rule of its installed tables names a group, because those groups are fixed at installation.

### Bounds

| Bound | Value |
| --- | --- |
| One action | One group, and at most one person |
| Changes by one person | 30 in 10 minutes |
| One action at a remote store | 10 seconds, at most 6 requests, and 1 MiB for each answer |
| Outer groups read for rule 5 | 999. More is refused |
| A name | 2 to 64 printable characters with the prefix, without `"` or `\` |
| An id | 1 to 128 printable characters |
| A delete | Only a group with no members |

### Outcomes

| Condition | Status | Code |
| --- | --- | --- |
| Changed, or already so | `succeeded` | |
| The ledger or the store refuses | `denied` | `permission_denied` |
| The person has no usable sign-in at the store | `denied` | `sign_in_needed` |
| The caller is not a person | `denied` | `no_person` |
| The group is not named, is protected, or does not exist | `denied` | `group_not_managed` |
| The group's members are decided by a rule or another directory | `precondition_failed` | `kept_elsewhere` |
| The name is in use; the group has members; the person is not in the store | `precondition_failed` | `name_taken`; `not_empty`; `unknown_member` |
| A bad id or name | `invalid` | `invalid_request` |
| Too many changes | `unavailable` | `limit_reached` |
| The store failed and nothing was changed | `unavailable` | `unavailable` |
| The answer was lost | `uncertain` | `provider_unconfirmed` |

### Conformance

The suite above is extended, with the same people, groups and `kit` fixture. Every provider that declares it
can manage MUST pass both parts. SD-032 section 8 lists what it shows.
