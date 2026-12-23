# Identity directory

`batten.directory` implements `batten.directory/1`
([CONTRACT-036](../../02-design/contracts/CONTRACT-036-identity-directory.md)): an application asks
who the current person is and, as far as that person may see, which other people and groups there are.
An admin view uses it to find whom to give access to. It only reads.

**What exists today.** The local host serves a directory of the people and groups it already has, so an
admin view runs and can be tested without a workspace. No Databricks provider exists: the Databricks
hosts refuse an application that declares `directory`, and the refusal names it. Only Python hooks
reach the port.

## Declare

```python
settings = {"directory": {"read": ["self", "people", "groups", "members"]}}
```

| Grant | Shows | Calls |
|---|---|---|
| `self` | The current person and their own groups | `get_current_user_identity()`, `get_groups_by_user_id(own_id)` |
| `people` | Other people | `list_user_identities()`, `find_user_identities(text)`, `get_user_by_id(id)` |
| `groups` | Which groups exist | `list_groups()`, `find_groups(text)` |
| `members` | Who is in which group | `list_user_identities(group_id=...)`, `get_groups_by_user_id(other_id)` |

Each call needs exactly one, and none includes another. With a permission ledger each is the request
`directory/read/<grant>` (risk `data`).

## Use

```python
async def find_people(call, context, proceed):
    directory = context.directory()
    page = await directory.find_user_identities(call.inputs["text"], limit=20)
    people = [
        {"subject": p.subject, "name": p.display_name}
        for p in page.items
        if p.subject is not None
    ]
    return OperationOutcome("succeeded", call.key or "", {"people": people})
```

- **Store the right value.** In an access record (CONTRACT-035) a person is their `subject` and a
  group is its `id`. A person's `id` is the directory's own and matches no access record: an allow row
  with it gives nothing, and a deny row with it excludes nobody. Neither raises an error.
- **A result is not authority.** Your operation still decides who may assign whom. Do not build an
  `Actor` from a `UserIdentity`.
- **Nothing shown is not nothing there.** `None` and an empty page mean that the directory showed this
  person nothing. Do not remove access because of it. When the directory says that they may not look,
  the call raises `permission_denied`.
- **Giving access does not admit.** Somebody who is not on the host's roster still cannot sign in.
- **Jobs have no person.** Every call from a job is `no_person`.

Pages hold up to 100 entries. Pass `next_cursor` back with the same arguments for the next page. A
listing stops at 1,000 entries with `truncated`, so offer a search instead of paging. One invocation
may make 10 calls and read 500 entries, and then gets `limit_reached`. Search text has 2 to 64
characters.

`DirectoryError.code` is `not_declared`, `permission_denied`, `no_person`, `invalid_request`,
`limit_reached`, `unavailable`, `capability_unavailable` or `audit_unavailable`.

## Run it on the local host

Declare `directory` in `capability_settings`, and say who may see everyone:

```python
LocalApplication(
    ...,
    people={
        "ana": {"profile": {"name": "Ana"}, "operations": ["find"], "directory": "all"},
        "ben": {"profile": {"name": "Ben"}, "operations": ["find"]},
    },
    memberships={"reviewers": ["ben"]},
    capability_settings={"directory": {"read": ["self", "people", "groups"]}},
    hooks={"find": find_people},
)
```

Ana sees everyone. Ben sees only their own entry and groups and is refused the rest, so sign in as
each to test the view and its refusal. The names in `memberships` are the groups, and the entitlement check
uses the same ones, so an access record written from a result is decided on the next call. Somebody
the host has revoked is listed with `active` false. The `job_subject` is not listed.

Here a person's `id`, `subject` and `login` are one value, and a group's `id` is its name. An
application that stores the wrong one works locally and fails elsewhere, so also test with a fixture
whose values differ, as below.

A prepared release declares `directory` in `capabilities.json`. `batten run` fills it from the fixture
actors: `id`, `name`, `groups`, and `"directory": "all"` on an actor who may see everyone. The
release starts, but its TypeScript hooks cannot call the port, and will not: they are withdrawn
(SD-037). Whether your authoring tool keeps
the extra field on an actor is for you to check.

## Test with the in-memory provider

```python
from batten.capabilities import DirectoryBindingConfig, HostCapabilities
from batten.directory import GroupIdentity, UserIdentity
from batten.directory.memory import FixturePerson, MemoryIdentityDirectory

directory = MemoryIdentityDirectory(
    [
        FixturePerson(UserIdentity("1", "user:ada@example.com", "ada@example.com", "Ada", True),
                      ("g-1",), view="all"),
        FixturePerson(UserIdentity("2", "user:sam@example.com", "sam@example.com", "Sam", True)),
    ],
    [GroupIdentity("g-1", "Reviewers")],
)
capabilities = HostCapabilities(
    gate, capture, settings, directory=DirectoryBindingConfig(directory, directory.own_id)
)
```

`view="all"` sees everyone. The default, `self`, sees only themselves and their own groups and is
refused the rest, so one person of each kind tests the view and its refusal. Keep ids, subjects and
display names different from each other in a fixture, so that a mix-up fails the test.

## Write a provider

Implement `batten.directory.Backend`, and add a factory for it to `tests/directory`. The suite there
must pass. Ask the directory as the actor you are given, raise `DirectoryError("permission_denied")`
when it refuses them, and never answer a refusal with an empty page.
