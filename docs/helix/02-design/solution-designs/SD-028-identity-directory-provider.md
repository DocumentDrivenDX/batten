---
ddx:
  id: SD-028
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-017
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: batten.databricks-remaining-work
      kind: informed_by
---

# SD-028: An identity directory provider

**Status**: Accepted (owner, 2026-12-16; section 13). Slices 1 and 2 are built: the port, the
in-memory provider, the conformance suite and the local host, with
[CONTRACT-036](../contracts/CONTRACT-036-identity-directory.md) as the contract. No Databricks provider
exists. The workspace check ran on 2026-12-16 and found that an App cannot read the directory with the
person's forwarded token (section 8.1). It covered one person and one workspace, and no workspace
administrator was checked. Section 14 lists what building the slices changed.

## 1. Why

An application that manages access has to name people and groups. Its admin view shows who is
signed in, finds a person or a group, and assigns them to a resource.

Batten has no call for this. On main at `88154989`:

- The Databricks host reads only the current person's own groups, from the workspace's `Me` with
  their own token (`WorkspaceMe` in `hosting/databricks/identity.py`).
- Application code gets the `Actor`. It does not get that person's groups.
- No call lists other people or groups. `batten.notify.Directory` only resolves one known recipient
  to an address.
- A group admits nobody. Admission by group is R11 in the
  [remaining-work record](../databricks-remaining-work.md), and was not built at that commit. It was built
  for a prepared worker later, on 2026-12-17 (#193), and has not been run on a workspace.

This design adds a port, the **identity directory**, with at least two implementations:

1. an in-memory **fixture provider**, for the local host and for tests;
2. a **Databricks provider**. SCIM is how that one might get its answers. It is not part of the port.

One conformance suite checks both (section 9).

## 2. The port

### 2.1 Where it lives

The design follows three existing ports:

- **`batten.governed`** (CONTRACT-017): runs as the signed-in person, takes their token from a host
  `Credentials` binding, and never falls back to a service identity. Its providers are
  `batten.governed.sqlite` and `batten.governed.databricks`.
- **`batten.notify`** (CONTRACT-022): a client over a `Backend` protocol, with an in-memory
  implementation, `batten.notify.memory`, that both tests and the local host use.
- **`batten.storage`** (CONTRACT-006): one conformance suite over every provider kind, with a fake
  service behind the Databricks one (`tests/storage`).

| Module | Package | Holds | May import |
| --- | --- | --- | --- |
| `batten.directory` | `packages/batten` | The value types, the `Backend` protocol, the `IdentityDirectory` client, errors, declaration parsing | `contracts` |
| `batten.directory.memory` | `packages/batten` | The fixture provider | `contracts`, `directory` |
| `batten.directory.databricks` | `packages/batten` | The Databricks provider, with the standard library only | `contracts`, `directory` |

Each module is a new entry in `ROOTS` (`scripts/boundary_model.py`), and its public names go in
`scripts/public-api.json`. `capabilities` gains permission to import the port in slice 1, and
`hosting.local` and `hosting.databricks` in the slice that binds a provider there. The hosts bind the providers and the portable modules import no host. The interface
is `batten.directory/1`. A new contract, with the next free number, is written in slice 1.

A Python hook reaches the port through its context, as it reaches every other capability:
`context.directory()`. The client is named `IdentityDirectory`, because `batten.notify` already has a
`Directory` and a `MemoryDirectory`.

### 2.2 The methods

The owner named eight calls. `ListUserIdentities()` and `ListUserIdentities(groupId=...)` are one
Python method with an optional `group_id`, so there are seven methods. The owner accepts this.

| Asked for | Method | Answer |
| --- | --- | --- |
| `GetCurrentUserIdentity()` | `get_current_user_identity()` | `UserIdentity` |
| `ListUserIdentities()` | `list_user_identities(*, limit=50, cursor=None)` | `Page[UserIdentity]` |
| `ListUserIdentities(groupId=...)` | `list_user_identities(group_id=..., limit=50, cursor=None)` | `Page[UserIdentity]` |
| `FindUserIdentities()` | `find_user_identities(text, *, limit=50, cursor=None)` | `Page[UserIdentity]` |
| `GetUserById()` | `get_user_by_id(id)` | `UserIdentity` or `None` |
| `ListGroups()` | `list_groups(*, limit=50, cursor=None)` | `Page[GroupIdentity]` |
| `FindGroups()` | `find_groups(text, *, limit=50, cursor=None)` | `Page[GroupIdentity]` |
| `GetGroupsByUserId()` | `get_groups_by_user_id(id, *, limit=50, cursor=None)` | `Page[GroupIdentity]` |

All are asynchronous and all only read. No method takes an actor or a credential: the client is
bound to the call's scope, so an application cannot ask as somebody else.

### 2.3 The values

```python
@dataclass(frozen=True)
class UserIdentity:
    id: str                    # the directory's own id for the person
    subject: str | None        # what Actor.subject is, or would be, for them on this host
    login: str | None
    display_name: str | None
    active: bool | None

@dataclass(frozen=True)
class GroupIdentity:
    id: str                    # the id the host's identity provider reports for a member
    display_name: str | None

@dataclass(frozen=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    next_cursor: str | None
    truncated: bool            # the listing has more than this port will read
```

**`subject` is one field more than the owner listed, and the design needs it.** An entitlement row
for a person is matched against `Actor.subject` (CONTRACT-035). On Databricks that is
`user:<email>`, not a SCIM id. A row written with the SCIM id would match nobody. An allow row would
then give nothing, and a deny row would exclude nobody, with no error in either case. The host
supplies the rule that makes a subject from a login. The provider does not invent one, and the
application does not build one.

`None` in a field means the directory did not report it to this person. It is never guessed. An
application must not grant anything to a person whose `subject` is `None`.

**Never returned:** tokens or credentials; any email address beyond the login (the login may itself
be one); entitlements, roles or permissions, both the platform's and batten's; phone numbers, titles
or other profile fields; the total number of matches; the platform's raw answer.

### 2.4 Errors

`DirectoryError` carries a stable code and no name, id or search text.

| Code | When |
| --- | --- |
| `not_declared` | The application did not declare this kind of read |
| `permission_denied` | The ledger does not allow it, the lease has ended, there is no token for this person, or the directory refused them |
| `no_person` | The caller is not a person (a job or a service) |
| `invalid_request` | A bad id, text, limit or cursor |
| `limit_reached` | This invocation has used up its reads (section 5) |
| `unavailable` | The directory did not answer, answered too late or too large, or answered in a form the provider does not understand |
| `capability_unavailable` | The host has no provider bound. The host refuses to start |
| `audit_unavailable` | The audit record could not be written, so there is no result |

Two rules matter most:

- **A refusal the directory reports is never turned into an empty page.** It is `permission_denied`.
  Otherwise an application would take a missing permission for an empty group. A directory may also
  leave people out without saying so, and a provider cannot detect that. An empty page therefore
  means "nothing was shown to this person", not "there is nothing".
- **`None` from `get_user_by_id` means "not shown to this person".** It does not prove that the
  person does not exist. An application must not remove access because of it.

## 3. What a person can see, and what a result is worth

The answer depends on the current person's permissions **in the directory**. Batten adds no policy of
its own about who may see whom.

| Implementation | How it guarantees this |
| --- | --- |
| Fixture | Each fixture person is declared with a view of `self` or `all`, and `self` is the default. With `self` they see their own identity, also by its id, and their own groups. Every other read is `permission_denied`, the same for an id that exists and one that does not |
| Databricks | Every read is sent with that person's own token, so the workspace decides. The provider keeps nothing between calls, so one person's answer can never reach another |

With the forwarded token, the only one an App gets, the workspace refused every read of other people and
groups (section 8.1). An empty list with no sign that people were left out was seen only with the person's
own full token, which an App never gets. What the forwarded token would show if it had the scope is not
known, so a provider must still allow for silent omissions.

Two other checks run before the directory is asked. The application's operation has its own roles
(deny by default, CONTRACT-035 rule 7), so the application decides who may open its admin view. The
application itself needs the grant in section 6.

**A result is never authority.** It gives the application an id to show and to store, and nothing
else:

- `Identity.check`, `decide` and the permission ledger never read the directory.
- A `UserIdentity` is not an `Actor`. An application must not build one from it.
- Being able to find a person does not let the caller assign them. The application's own operation
  decides that.
- `active` is for display. An inactive person is stopped at sign-in, not by this field.

## 4. The credential

### 4.1 The two choices on Databricks

| | The person's forwarded token | The application's service principal |
| --- | --- | --- |
| Who decides what is visible | The workspace, for each person | The principal's permissions, the same for everyone |
| If the application has a bug | The person sees at most what they could already see in the workspace | Any caller may see everything the principal sees |
| What batten must add | Nothing | A policy of its own about who may see whom, kept in step with the workspace by hand |
| What the operator must set up | The App's user API scope, if one is needed, and each person's consent | Directory permissions for the principal, perhaps administrator rights |
| In a job | No answer | An answer, with no person behind it |
| If a non-administrator sees little | The admin view works only for people with enough rights in the workspace | The view works for anyone the application lets in |
| In the platform's own logs | The person | The application |

**Decided (owner, 2026-12-16): the person's forwarded token, and only that.** The owner asked for results that
depend on the person's permissions, and only this choice gets them from the system that holds those
permissions. The host already holds this token for the length of the request (`TokenVault`) and
already sends it to the workspace for `Me`.

Deny by default:

- There is no fallback to the service principal, and no setting that adds one.
- No token, an ended request or a token for someone else is `permission_denied`.
- The host does not start a release that declares the directory unless it verifies tokens (`token`
  mode), as it does today for entitlements. In `headers` mode nothing shows that the token belongs to
  the named person.
- The token goes only to the workspace host the deployment names, over HTTPS, and redirects are
  refused, as `WorkspaceMe` does.

If the workspace check shows that people who must manage access cannot read the directory, the design
comes back to the owner. It does not switch credentials quietly.

### 4.2 The fixture provider

It uses no credential. It answers for the actor the host resolved, from the declared fixture.

### 4.3 Jobs

A job has no person. Every method answers a batch or service actor with `no_person`, on every host,
before any provider is asked. A job that needs to know whether a person is still admitted asks
`context.person(subject)` (#144).

## 5. Bounds

| Bound | Value |
| --- | --- |
| Page size (`limit`) | 1 to 100, default 50. Anything else is `invalid_request`, not a silent cut |
| One call | One page, and at most 3 requests to the directory |
| One listing, over all its pages | 1,000 entries. The last page has `truncated=True` and no cursor |
| One invocation of an operation | 10 directory calls and 500 entries. A call made after either is used up is `limit_reached` |
| One answer from the directory | 1 MiB, with a 5 second deadline for the whole call |
| An id | 1 to 256 printable characters |

- There is no "read all" method. A person is expected to search, not to page through a directory.
- The count for an invocation belongs to its context. A second `context.directory()` in the same hook
  does not start a new count.
- **A page never crosses the 500 entries.** The client lowers `limit` to what is left before it asks.
  After 480 entries, a call for 50 asks for 20 and returns them with a cursor. The next call in that
  invocation is `limit_reached`, and a later invocation can go on from the cursor.
- A call takes its share of the 500 before it asks and gives back what it did not use. Calls made at
  once therefore cannot pass the ceiling together, and one may be `limit_reached` although an earlier
  one later gives some back. A call that is refused before it reaches the directory does not count.
- A page may hold fewer items than `limit` and still have a cursor. Only a missing cursor means the
  end.
- **The cursor is opaque to the application.** It holds the method, a digest of the arguments and a
  position, and is at most 512 bytes. A cursor that is malformed, names a position outside the
  listing's 1,000 entries, or is used with another method or other arguments is `invalid_request`.
  It carries no authority, because each page is read as the current person and checked again. It
  therefore has no signature, and any instance of the host can take it. Somebody who edits the
  position of a cursor only moves within a listing they can already read, and this is not detected.
- A person added or removed between two pages may be missed or shown twice. The port promises no
  snapshot.

**What Find takes.** Plain text of 2 to 64 characters after trimming. It matches without regard to
case, anywhere in the display name or the login, or in a group's display name. There are no
wildcards, fields or filter expressions. Two characters is the minimum because some names are that
short. Control characters, `"` and `\` are refused, because a provider may have to place the text
inside a quoted filter. The provider still quotes it.

Nothing is cached in version 1.

## 6. Grants and audit

### 6.1 What an application declares

```json
"directory": {"read": ["self", "people", "groups", "members"]}
```

**One rule: each call needs exactly one grant, named for what the call shows.** No grant includes
another.

| Declared | Permission key | Risk | Shows | Calls |
| --- | --- | --- | --- | --- |
| `self` | `directory/read/self` | data | The current person and their own groups | `get_current_user_identity`; `get_groups_by_user_id` with their own id |
| `people` | `directory/read/people` | data | Other people | `list_user_identities` without a group, `find_user_identities`, `get_user_by_id` |
| `groups` | `directory/read/groups` | data | Which groups exist | `list_groups`, `find_groups` |
| `members` | `directory/read/members` | data | Who is in which group | `list_user_identities(group_id=...)`; `get_groups_by_user_id` with anyone else's id |

Membership is the same fact from either side, so both calls that show it need the same grant.

The client has to know whether an id is the current person's own before it picks the grant. The host
gives it that id when it binds the call, without asking the directory. On Databricks it is the
workspace user id already checked against `Me`, and locally it is the actor's subject. If the host
has no such id, the call counts as one about somebody else and needs `members`.

The operator approves these in the permission ledger (CONTRACT-027) before the application starts.
The ledger is asked again at every call, so revoking a grant stops the next one. As for other
capabilities, a local host with no ledger bound still requires the declaration. An undeclared read is
`not_declared`.

### 6.2 What is recorded

Every call writes audit frames through the shared `recorded` helper: `started`, then how it ended. If
the first cannot be written the directory is not asked. If the last cannot be written the application
gets no result. Refusals are recorded too. A call refused before it is admitted has one frame, with the
code. `limit_reached` is decided after admission, so it follows `started`.

| In the frame | Not in the frame |
| --- | --- |
| The person who asked, as the frame's actor, and the request id | The search text |
| The grant and the method: `directory:read:people:find_user_identities` | The id of the person or group asked about |
| `ok items=12 truncated=false`, or the error code | The id, subject, name or login of any person or group returned |

The right-hand column is about the people and groups asked about or returned. It does not cover the
asker: on Databricks the actor's subject is `user:<email>`, and every frame batten writes names its
actor.

The operation name follows `people:read:roster` (#144), with the method added at the end. The
permission guard takes the key from the third part, so `directory:read:people:...` is checked as
`directory/read/people`.

`recorded` passes its outcome callback only the error, not the result. The client therefore keeps the
count and `truncated` in a variable that the call sets and the callback reads. `recorded` does not
change.

The search text stays out because it is often a person's name, and the audit record is kept longer
and read by more people than the answer. The ids stay out for the same reason, as #144 does for the
person a job asks about. What an administrator needs to see later is who was **given** access. The
application's own assigning operation records that, under its own audit attributes.

## 7. The fixture provider

`MemoryIdentityDirectory` in `batten.directory.memory` takes a frozen fixture: people, groups, who belongs to
which group, and each person's view. It can also take the set of revoked subjects, which may change. A person is a `FixturePerson`. Listings are ordered by display
name, then id. An id that nobody has gives an empty page or `None` to a person who sees `all`. It does no I/O. Tests and the local host use the same class.

The local host fills it from what is already declared:

| Directory field | Bundled application (fixture actors) | `LocalApplication` |
| --- | --- | --- |
| A person's `id`, `subject` and `login` | The actor's `id` | The key in `people` |
| `display_name` | The actor's `name` | `profile.name`, if there is one |
| `active` | `true`, and `false` once revoked | The same |
| A group's `id` and `display_name` | Each name in an actor's `groups`, as `fixture_groups` reads it | Each key of `memberships` |
| The person's view | A new optional `directory: "all"` on the actor. Absent means `self` | A new optional `directory: "all"` on the entry |

- The group ids are the ones the local host already gives to entitlements, so a row written from the
  admin view is decided correctly on the next call.
- The identity that jobs run as is not a person and is not listed.
- A group exists only if someone is declared in it, or if `memberships` names it with nobody.
- Locally a group has one name, so its id and its display name are equal. An application tested only
  locally could store the display name by mistake. The shared test fixture therefore uses ids that
  differ from display names and subjects that differ from ids.

With two fixture people, one with `all` and one without, an application can test its admin view and
its refusal without a workspace.

**A bundled application cannot call the port from its own code yet.** A bundle's hooks are
TypeScript, they reach only the capabilities in the hook's table (`batten.nodehook`), and the bundled
local host gives that table nothing for a directory. A release that declares one starts. No call is
planned: SD-037 makes hooks Python and removes the TypeScript hook runtime. The port serves Python hooks.

## 8. The Databricks provider: what must be checked

This is the list as it was written before the check. Section 8.1 has what the check found.

Before the check, the only known fact about a workspace was that one earlier run saw `Me` list a
person's own groups with an id and a display name. The public documentation suggests some answers. It does not
settle them:

- It lists `iam.access-control:read` and `iam.current-user:read` as the scopes an App gets when it
  selects none, and says they allow reading basic identity
  ([Apps authorization](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/auth)). It does
  not say whether they allow listing other people.
- It lists the calls that read users and groups under a separate SCIM scope
  ([API scopes](https://docs.databricks.com/api/workspace/scopes)). Whether an App may ask for that
  scope is not known here.

A later run on the dev workspace answers this list. It needs two people, one a workspace
administrator and one not, and fabricated groups. An administrator has to create those groups.

| # | Question | Why it matters |
| --- | --- | --- |
| 1 | Which scope must the App declare for the forwarded token to list users, read one user, list groups and read one group? Can an App ask for it, and does it need an administrator's consent? | Without it the recommendation in section 4 does not work |
| 2 | What does a non-administrator get from each of those four reads: everything, some fields, only themselves, or a refusal? Does it say when it has left people out? | Decides who can use an admin view, and which fields may be `None` |
| 3 | Can a person read the groups of **another** person, and the members of a group they are not in? Are nested members included? | `get_groups_by_user_id` and `list_user_identities(group_id=...)` |
| 4 | Do a group's members come with a login, or only with an id and a name? | If only ids come back, a page of members may not fit in 3 requests |
| 5 | Is a group's id in a listing the same as its id in that member's `Me`, for workspace groups and for account groups? | Entitlements match on the `Me` id. If they differ, a row written from the directory matches nobody |
| 6 | Is a person's id the same in the workspace and the account? Does it change if they are removed and added again? Does the login always equal the forwarded email, in the same letter case? | The `subject` rule, and whether a stored id stays good |
| 7 | Does a workspace listing show everyone who can open the App, or only people added to the workspace? Is an account-level API needed, and does it accept this token? | Workspace API against account API |
| 8 | Do paging by position, a fixed order and a "contains" filter work for both users and groups? What page size is allowed? | The cursor, and Find |
| 9 | What are the rate limits, per person or per workspace, and does a refusal say when to try again? | The bounds in section 5. The host's own `Me` reads may share the limit |
| 10 | How large is the answer for a group with many members, and can the members be left out or paged? | The 1 MiB cap |

The provider is not built until 1 to 6 are answered. Question 6 is among them because a wrong
`subject` fails silently, for an allow row and for a deny row. If the answer is that no safe rule
exists, the provider returns `subject=None` for everyone, and an application can then assign groups
but not people. If the workspace cannot answer one method within
the bounds, that method raises `unavailable` there and the service inventory lists it as a gap. The
provider does not approximate.

### 8.1 What the check found

Observed on the dev workspace (Azure) on 2026-12-16 with a small test App. All directory calls only read.
The App and its source folder in the workspace were deleted after the check, and a listing showed nothing
left under the test name.

**Main finding. An App cannot list or read other people or groups with the person's forwarded token.**
The workspace refuses the token because it lacks a scope, and Apps refuses to add that scope. Of the
directory reads tried, only `Me` worked. The Databricks provider in section 4 cannot be built on what was
observed here.

**Who was checked.** One person, who is an account administrator but not a workspace administrator. Two
tokens were used:

- **The forwarded token**, which is what an App gets. It was read once from a browser sign-in and several
  times from a command-line call to the App. The results were the same.
- **The full token**, which is that person's own command-line token with the scope `all-apis`. An App never
  gets it. It shows what the APIs do once the scope is not in the way.

**Not checked:**

- what a workspace administrator sees, and whether one is offered more scopes;
- a second person, so also what somebody sees who is no administrator of any kind;
- groups made for the test, on 2026-12-16: only groups that already existed were read. The checks of
  2026-12-18 below made two at the account level, which could not be assigned to the workspace, and two in
  Entra, which did not reach Databricks.

#### The forwarded token

| Read | Answer |
| --- | --- |
| `Me` on the workspace (`/api/2.0/preview/scim/v2/Me`) | 200, with the person's id, login, name and groups |
| Workspace `Users` and `Groups`, as a list or by id, also the person's own id | 403 `Provided OAuth token does not have required scopes: scim` |
| Account `Me`, `Users` and `Groups` through the workspace host (`/api/2.0/account/scim/v2`) | 403, the same text with `all-apis` |
| The newer identity API (`/api/2.0/identity/users`, `/groups`) | 403, the same text with `identity` |
| The account host itself | 400 `Unable to load OAuth Config`, also with the full token |

With no scope selected, the App gets `iam.access-control:read` and `iam.current-user:read`. They do not
allow reading other people.

**Scopes the App refused.** `scim`, `identity`, `access-management`, `all-apis`, `iam.users:read` and
`iam.groups:read` each gave `The specified scope scim is not a valid scope`, with its own name in the text.

**Scopes the App accepted.** No administrator was needed: `ai-functions`, `ai-gateway`, `apps`,
`catalog.catalogs`, `catalog.connections`, `catalog.schemas`, `catalog.tables`, `dashboards.genie`, `files`,
`files.files`, `genie`, `model-serving`, `postgres`, `sandbox`, `serving.serving-endpoints`, `sql`,
`vector-search` and `workspace.workspace`. With all 18 set at once, every refusal above stayed the same.
The API does not list the scopes it offers, so this list comes from trying names and may miss some.

#### The full token

| Read | Workspace API | Account API through the workspace host |
| --- | --- | --- |
| List people | **200 with an empty list**, total 0, and no sign that anything was left out | All people in the account |
| Read one person, also oneself | 403 `... is only accessible by admins.` | 200, without their groups |
| List groups | 200, with id and display name only | All groups in the account |
| Read one group | 403 `... is only accessible by admins.` | 200, with members if it has any |

The right-hand column is what an account administrator gets. Others may get less. On 2026-12-16 the newer
identity API refused this person's reads of other people and groups (`/api/2.0/identity/users`, `/groups`,
a group's members, another person's details) with 403 `This API is disabled for users without admin
status`. Its calls about the person themselves answer; the check of 2026-12-18 below used one of them.

#### The questions

| # | State | Answer |
| --- | --- | --- |
| 1 | Answered, except for a workspace administrator | The workspace asks for `scim`. An App cannot ask for it |
| 2 | Partly | With the forwarded token: a refusal. With the full token, the workspace gives an empty list of people without saying so, and group names |
| 3 | Partly | Not with the forwarded token. With the full token, only through the account API: members can be read, and a nested group is one entry, not expanded. A person's groups cannot be read from that person's entry, and filtering by member is refused with 400 |
| 4 | Answered, from the account API | A member has an id, a display name and a reference that tells a person from a group or a service principal. There is no login |
| 5 | Partly | Where a group was in both the workspace and the account, the id was the same, and it matched `Me`. The two `Me` answers differ: the account's named seven groups and the workspace's two, with one in common |
| 6 | Partly | For this person the id was the same in both, and the forwarded email equalled the login exactly. Every login in the account was lower case, so letter case is not tested. Removing and adding somebody again was not tried |
| 7 | Partly | The account API shows people the workspace API does not. It does not accept the forwarded token. Whether a workspace listing shows everyone who can open the App is not known |
| 8 | Answered for the account API | `startIndex` and `count` page without gaps or repeats. People come in id order. "Contains" ignores case for both people and groups. The account was too small to find a page ceiling: `count=10000` was accepted |
| 9 | Not answered | About a hundred reads in a row met no limit and showed no rate limit header |
| 10 | Partly | A group with 73 members was 8 KB. `excludedAttributes=members` leaves them out. Paging of members was not tried |

#### What this means for the design

- **Two risks were seen, both only with the full token.** An empty list of people can mean "you may not see
  them". And a group's member list
  can be wrong: six of the seven groups in the account's `Me` had no members when read as groups. All six
  have an external id, so their members are probably kept in the external identity provider.
- **A group from an account listing is not always safe to store.** Six of those seven groups were missing
  from the workspace's `Me`, which is what the host reads. An entitlement row for one of them would not
  match this person.
- **The same fact decides how far admission by group (R11) reaches.** The host can use only the groups in the
  workspace's `Me`. The account's `Me` refuses the forwarded token with 403. A group that is missing from
  the workspace's `Me` could therefore admit nobody. See the check of Entra groups below.
- **Slice 4 stays unbuilt.** Section 4 says that the design comes back to the owner in this case. Nothing
  here changes the credential: there is still no fallback to the service principal.
- **What would reopen it:** Databricks lets an App ask for `scim`, or a workspace administrator turns out to
  be able to add it.

#### Groups from the external identity provider (2026-12-18)

A second read-only check, with the same person and the full token. One test App was used for one read and
then deleted. A listing afterwards showed nothing left under the test name.

**What batten reads today.** The workspace's `Me` named two groups:

- a group from the external identity provider (Entra ID), which is assigned to the workspace;
- the workspace's own `users` group.

The id and the display name of the Entra group were the same in the workspace's `Me`, in the account
listing and in the newer identity API's list of the person's own groups (below). Every entry in `Me` had
the type `direct`.

**Which groups come from Entra.** Six of the seven groups in the account's `Me` have an external id in the
form Entra uses. This was read from the id's form; a later check looked one of them up in Entra and found
the same group (below). The seventh group has no
external id, and every user in the account is a member of it.

**Why six are missing from the workspace's `Me`.** None of the six is assigned to the workspace: five Entra
groups and the account-wide group. Of the person's seven account groups, exactly one is assigned to the
workspace, and that one is also the only one of the seven in the workspace's `Me`. This fits the explanation that the workspace's `Me` shows only groups assigned to the
workspace. It was not tested by assigning a group, so it is not yet a fact.

**Members of Entra groups.** Read as groups through the account API, all six had no members, although this
person is in them. Their members are probably kept in Entra and are not visible there.

**Nested groups from Entra: not seen.** This person is in no nested Entra group. Nesting of groups made in
Databricks was checked afterwards (below). Nested groups made in Entra for a later check did not reach
Databricks at all (below).

**A call that lists all of a person's groups.** `GET /api/2.0/identity/me/transitive-parent-groups` is a
beta call about the person themselves, not about others, so the admin-only refusal above does not apply to
it. Its documentation says it lists direct and inherited groups. With the full token it returned
eight groups: all seven from the account's `Me`, unassigned ones too, and the workspace's `users`. With the
App's forwarded token it was refused: 403 `Provided OAuth token does not have required scopes: identity`.
`GET /api/2.0/identity/me` was refused the same way. Apps refuses the scope `identity` (above), so batten
cannot use these calls either.

**What this means for R11.** With the token batten has, the workspace's `Me` is all it can read. An Entra
group that is not assigned to the workspace probably admits nobody.

#### Groups made in Databricks, nested (2026-12-18)

This covers groups made in Databricks. Groups made in Entra are the next check.

**What was done.** With the same login and the full token, two test groups were made at the account level:
a parent and a child. The child was made a member of the parent, and the person a member of the child only.
Everything was removed afterwards (below).

**What the reads showed straight away:**

| Read | Child (direct) | Parent (only through the child) |
| --- | --- | --- |
| The account's `Me` | Listed, type `direct` | Listed, type `indirect` |
| The transitive call above | Listed | Listed |
| The workspace's `Me`, which batten reads | Not listed | Not listed |

Neither group was assigned to the workspace, so the workspace's `Me` was expected to leave both out.

**No new token was needed.** The token used was issued about 17 minutes before the change. The new
memberships showed at once, and so did their removal. Only command-line tokens were used here. Whether a
browser sign-in token shows a change at once was not checked.

**Assigning the parent to the workspace did not succeed.** No test App was made, because nothing was
assigned.

- The newer identity API, called on the workspace host, answered 403 `This API is disabled for users without
  admin status`. That was `POST /api/2.0/identity/workspace-assignments`, with and without the account as
  parent.
- The account API (`PUT /api/2.0/accounts/{account}/workspaces/{workspace}/permissionassignments/principals/{id}`)
  was sent to the workspace host, because the profile names the workspace. It answered 404: the call reached
  the wrong host and was not refused.

Calling the account host needs a profile signed in there. That is a new browser sign-in by a person at the
keyboard. The account host refused the workspace token earlier (above).

**Removed and checked.** Both memberships and both groups were removed. Afterwards:

- a filtered listing and the full account group listing showed no test group;
- the account's `Me` named seven groups again, the transitive call eight, and the workspace's `Me` two;
- the workspace's permission list and the list of Apps had nothing under the test name.

#### Groups made in Entra, nested (2026-12-18)

**What was done.** With the person's existing Azure command-line sign-in, two security groups were made in
Entra: a parent and a child. The child was made a member of the parent, and the person a member of the
child only. Entra listed both memberships at once. Nothing was made in Databricks.

**What Databricks showed: nothing, for 67 minutes.** Every 3 minutes, with the same Databricks login and the
full token, these were read: the account's `Me`, the workspace's `Me`, the transitive call above and a
filtered account group listing. None of them named either group at any time. The account's `Me` stayed at
seven groups, the transitive call at eight and the workspace's `Me` at two. At the end a "contains" search
of the account and the workspace group listings found neither group. Microsoft gives about 40 minutes
between the cycles of its own provisioning service from Entra
([how provisioning works](https://learn.microsoft.com/en-us/entra/identity/app-provisioning/how-provisioning-works));
this waited 67.

**Why, probably.** No Entra application for Databricks provisioning was found among the tenant's
applications whose names mention Databricks. The group an earlier check called an Entra group was looked up
in Entra by its external id, and Entra gave the same name, so for that group the external id is the Entra object id.
An application under another name was not ruled out. What was seen fits automatic identity management,
where Databricks reads Entra itself and copies nothing on a schedule. There, as the vendor describes it, a
group probably gets a Databricks id only once somebody adds it in Databricks, for example an account administrator
in the account console or by assigning it to a workspace. Whether automatic identity management is on was
not read from Databricks, and the add was not tried: creating anything in Databricks was outside this check.

**Nesting of Entra groups: still not seen.** Neither group reached Databricks, so neither the account's
`Me` nor the transitive call could show the parent as inherited.

**Nothing was assigned.** The groups had no Databricks id, so there was nothing to assign to the workspace.
Assigning was not tried again in this check.

**Removed and checked.** Both groups were deleted in Entra and then removed from Entra's deleted items. An
Entra listing of groups whose names start with the test prefix, and of deleted groups, was empty. In
Databricks the account group listing had never shown them and showed nothing afterwards. Nothing was left
on either side.

**What this means for R11.** In this run a new Entra group did not reach Databricks on its own within an
hour, so it could not have admitted anybody through batten in that time. It probably has to be added in
Databricks and assigned to the workspace first, before it can reach the workspace's `Me`, which is all
batten reads. That was not tried.

**Still to check:**

1. Does adding a new Entra group in Databricks give it a Databricks id, who may do it, and is automatic
   identity management on? Until this is answered, that the add is needed is an inference.
2. Does a group appear in the workspace's `Me` once it is assigned to the workspace? This needs an
   account-host sign-in, or a workspace administrator. It applies to groups made in Databricks and from
   Entra.
3. Does a group that a person is in only through a nested group appear in the workspace's `Me` once that
   group is assigned? The account's `Me` reports it as `indirect` for groups made in Databricks.
4. Once an Entra group has a Databricks id, is its parent in Entra shown as inherited, and how soon
   does a change of membership in Entra show? This needs the answer to item 1 first.

## 9. Conformance suite

Every implementation must pass one suite. It follows `tests/storage/test_conformance.py` and
`tests/identity/test_identity_conformance.py`: the same tests, run over each provider by a
parametrized fixture.

- **`tests/directory/directory_people.py`** holds the shared fixture: fabricated people and groups, with one
  person who sees `all`, one who sees `self`, one inactive person, a person and a group with the same
  id, an empty group, and more than 1,000 generated people for the bounds.
- **`tests/directory/directory_kit.py`** builds each provider from that fixture and gives a test the
  context a hook would get. The suite's `kit` fixture lists the providers. The Databricks one will run
  against a fake workspace filled from the same people, as the storage suite runs against a fake
  Files API.
- **`tests/directory/test_directory_conformance.py`** is the suite. It calls through the
  `IdentityDirectory` client, so it covers the checks and the audit as well as the provider.

| Area | What every implementation must show |
| --- | --- |
| The eight calls | Each answers correctly from the fixture. A person's groups and a group's members agree. A field that was not reported is `None`. Nothing beyond section 2.3 is returned |
| Subjects | A returned `subject` equals `Actor.subject` for that person, and a returned group id equals the one the host reports for a member |
| Paging | Every item appears once over the pages of an unchanged directory. Limits of 0 and 101 are refused. A listing stops at 1,000 with `truncated`. The 11th call in one invocation, and any call after 500 entries, are `limit_reached`, also through a second `context.directory()`. A page that would cross 500 is cut to what is left and has a cursor. A cursor that is malformed, out of range, or from another method or other arguments is refused |
| Find | Case is ignored. One character, 65 characters, and quotes are refused. Filter syntax is taken as plain text |
| A person without rights | They see themselves and their own groups, and nothing about anyone else. A refusal the directory reports is `permission_denied`, never an empty page. The fixture provider always refuses. A provider whose directory filters silently returns only what that person may see. One person's answer is never given to another, also when both ask at once. A cursor from a person with rights gives a person without them nothing |
| Grants | Each call is refused without its one grant, and works with that grant alone. `get_groups_by_user_id` needs `self` for the caller's own id and `members` for any other |
| Refusals | Batch and service actors get `no_person`. An undeclared read is `not_declared`, and a revoked grant or an ended scope is `permission_denied`. A directory that fails or answers nonsense is `unavailable`; the client's own tests cover a late one, because the client holds the deadline. The provider is not asked where the refusal comes first |
| Audit | Each call records the person, the method and the count. Each refusal is recorded. Apart from the asker as the frame's actor, no frame holds the search text, or an id, subject, name or login of anyone asked about or returned. When audit fails there is no result |

The Databricks provider has more tests of its own: the token goes only to the workspace host, a
redirect is refused, a missing or ended token sends nothing, and the token appears in no error, log
or repr.

**A green suite on the fake does not show how a workspace behaves.** The fake repeats what we believe
about the workspace. That is why the provider waits for section 8, and why the fake is written from
the answers found there.

## 10. How it fits with access, sign-in and jobs

Three questions are separate, and each has its own owner:

| Question | Answered by |
| --- | --- |
| Who can I name? | The directory (this design) |
| Who may sign in? | The roster, and later an admitting group (R11, [SD-022](SD-022-a-persons-groups-on-the-databricks-host.md)) |
| What may they do to this resource? | `decide` over the entitlement rows (CONTRACT-035) |

**Entitlements.** The admin view writes a row with `subject_kind: person` and the person's `subject`,
or `subject_kind: group` and the group's `id`. The directory supplies that value and nothing more.
`decide` remains the authority, and reads a person's groups from the host's own verified read, never
from the directory.

**Sign-in.** A person who is given access and is not on the roster still cannot sign in. The directory
does not change that. The row waits and has no effect until they are admitted. The port cannot tell
the application who is admitted, so an admin view should say that access takes effect only once the
person can sign in. Giving a group access has the same limit today: its members still need a roster
entry each. R11 removes that limit for a group the operator marks as admitting. The operator does
that in the approved environment, and an application cannot. Where the deployment serves UMF tables, the
owner decided on 2026-12-18 that a group admits only people the operator has already added, with their
own database role; nobody is created from group membership (SD-022). There a row for a group's new member
waits until the operator adds them.

**Jobs.** `context.person(subject)` (#144) takes the same `subject` an admin view stores, so a later
job can ask about a person who was given access. Its answer comes from the pinned roster. Once R11 is
built, a person admitted only by a group is on no roster although they can sign in. SD-022 (3.6) settles
this: the answer is then the error `not_known` and never `None`, so a job that removes the access of people
who are not admitted does not remove too much.

**A reused login.** On Databricks a subject is built from the login. If a login is given to someone
else, old rows name the new person. The roster pins the person's id, so it refuses them until an
operator changes the entry. Admission by group keeps a pin of its own for this (SD-022, 3.4). An application
should store the directory `id` beside the `subject` and show when the two no longer agree. Whether
`decide` should compare ids is outside this design.

**Order to build.**

1. #144, which is merged.
2. This design's slices 1 and 2, which need nothing else.
3. The workspace check (slice 3), in the same run as SD-022's, since both need groups an
   administrator creates.
4. R11, with its answer for `context.person`. Without it, assigning a group on Databricks helps only
   people already on the roster.
5. The Databricks provider (slice 4).

R11 and slice 4 do not depend on each other in code. This order is so that an admin view on
Databricks does not offer assignments that cannot take effect.

## 11. Alternatives considered

- **A SCIM client for applications.** It ties every application to one platform's API, and the local
  host could not answer it.
- **The application calls the workspace through egress**, as `databricks-workspace` already allows.
  Each application would then repeat the paging, filtering and bounds. The operator would approve a
  whole host instead of "may read people", and the audit would show a request instead of a directory
  read.
- **The service principal, with batten deciding who may see whom.** See section 4.
- **A synchronised copy of the directory in the application's database.** It is stale, it holds
  everyone's names, and it no longer depends on the person who is looking.
- **Adding the methods to `batten.identity/1`.** That port decides whether a call may run. Keeping
  the two apart keeps "a result is never authority" true in the code.

## 12. Slices

1. **The port, the fixture provider and the conformance suite.** Built. Includes the contract, the
   declaration, the four permission keys, audit and `context.directory()`. Done when the fixture
   provider passes the whole suite.
2. **The local host.** Built. Fills the fixture provider from `people` and `memberships`, or from fixture
   actors, with the optional `directory: "all"`. Done when an example test writes an entitlement row
   from a found person and a found group, and `decide` follows both.
3. **The workspace check** in section 8, run by a person on the dev workspace. Its answers go into
   this record. Run on 2026-12-16, with parts not checked (section 8.1).
4. **The Databricks provider**, only if slice 3 answers questions 1 to 6. Done when it passes the same
   suite against a fake written from slice 3, and then runs as an App with two people.
5. **Withdrawn.** It planned directory calls for TypeScript hooks on the bundled local host. SD-037
   makes hooks Python and removes that runtime.

**Not covered:** creating, changing or removing people; creating groups or changing who is in them;
account administration; admitting anyone to a host; deciding access; synchronising a directory;
service principals as entries; inviting a person who is not in the directory; photos and other profile
fields; agent tools that read the directory directly.

## 13. Questions for the owner

The owner answered questions 1, 3 and 5 on 2026-12-16 and left 6 to the recommendation. Questions 2 and 4
were not answered one by one; slice 1 is built as recommended. After the workspace
check (section 8.1), questions 1 and 7 are back with the owner.

1. **Is the person's forwarded token the only credential on Databricks?** *Answered: yes*, with no
   fallback. If the check shows that the people who manage access cannot read the directory, decide
   again with that evidence. *Back with the owner:* the check showed that an App cannot read it with this
   token (section 8.1). Until the owner decides, the answer stands and slice 4 is not built.
2. **May `UserIdentity` carry `subject` as well as `id`?** Recommended: yes, and built so. Entitlement rows match on
   the subject, and a wrong value fails silently.
3. **Should who is in which group be a grant of its own, `members`?** *Answered: yes.* An operator
   can then let an application find people and groups without showing who belongs where.
4. **Should the audit record leave out the search text and the id asked about?** Recommended: yes, and
   built so. The cost is that the record cannot show whom somebody looked up.
5. **Are the bounds right: 100 to a page, 1,000 to a listing, 10 calls and 500 entries to an
   invocation, and 2 characters to search?** *Answered: start there.* The answer named 100, 1,000, 10
   calls and 2 characters. The 500 entries are built as recommended. They are chosen, not measured.
6. **Should R11 come before the Databricks provider?** *Decided by the recommendation: yes.* It holds back
   only that provider, and slices 1 and 2 do not wait for it. R11 should first say what
   `context.person` answers for someone admitted only by a group.
7. **Who supplies an administrator and a second person for the workspace check?** The login used so far
   could not create workspace groups. On 2026-12-18 it made two account groups, but could not assign one to
   the workspace (section 8.1). Recommended: name them before slice 3 starts, and share the run with SD-022.
   *Back with the owner:* the check ran with one person, who is not a workspace administrator. The
   administrator and the second person are not checked (section 8.1). Decide whether to check the
   administrator and the second person, and who assigns a test group to the workspace. Test groups made in
   Entra on 2026-12-18 did not reach Databricks within 67 minutes; they probably have to be added in
   Databricks first, which was not tried. Decide also who tries that add.

## 14. What building the slices changed here

Slice 1:

- **Section 2.1**: the providers also import `contracts`, for `Actor`. The hosts gain their import
  permission when they bind a provider, not in slice 1.
- **Section 3 and section 7**: a person with the view `self` may also read themselves by id. What an
  unknown id gives is now stated.
- **Section 5**: how calls made at once share the 500 entries, and that a refused call does not count.
- **Section 6.2**: which refusals have one audit frame and which have two.
- **Section 9**: the test files have other names, because pytest here needs test module names that are
  unique across directories. A directory that fails and one that answers nonsense have the same code,
  `unavailable`, as section 2.4 already said; this section had said that each has its own.

Slice 2:

- **Section 7**: the provider reads the revoked subjects at each call, because a person can be revoked
  while the host runs. The column for fixture actors said that `active` is always `true`; both kinds of
  local application use the same revocation, so both report it.
- **Section 7**: an unknown value of `directory` on a person refuses the start.
- **Section 9**: the suite also runs over the provider as the local host fills it, once from `people` and
  once from fixture actors. There an id, a subject and a login are one value, so the suite takes the
  expected people and groups from each provider's kit. Fixture actors cannot declare an empty group.
- **Databricks**: the hosts refused an application that declares `directory` before, but not every
  refusal named it. Now each does.
