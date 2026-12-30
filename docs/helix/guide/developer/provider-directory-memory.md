<!-- provider: batten.directory.memory -->
<!-- store: An in-memory directory built from fixture people and groups -->
<!-- evidence: Local tests; no Databricks provider exists -->
<!-- helix:publish audience=developer page=provider-directory-memory kind=reference voice=onboarding budget=300 -->
<!-- helix:source packages/batten/src/batten/directory/memory.py sha256:d24106b002f1635d -->
<!-- helix:source docs/helix/guide/developer/identity-directory.md sha256:28433d38498cb668 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-036-identity-directory.md sha256:a87ae6e1a60363a1 -->

# batten.directory.memory

`MemoryIdentityDirectory` is the only provider of `batten.directory/1`. An application asks who the current person is
and, as far as that person may see, which other people and groups exist. It only reads. A result gives an id and no
authority.

## Configuration

`MemoryIdentityDirectory(people, groups, revoked=())` takes `FixturePerson` entries (an `identity`, `groups` and a `view`
that defaults to `self`) and `GroupIdentity` values. The application declares `directory.read` with any of `self`, `people`,
`groups` and `members`.

On the local host the directory serves the people and groups the host already has. A person's
`directory` entry in `people` (for example `"all"`) says who may see everyone. `memberships` names the groups.

## Minimal example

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

Ana sees everyone. Ben sees only their own entry and groups and is refused the rest. See [Identity directory](identity-directory.md).

## Local testing

This provider is its own test double. Sign in as each fixture person to test a view and its refusal. Tests are in
`tests/directory`.

## Known limits

- No Databricks provider exists. The Databricks hosts refuse an application that declares `directory`, and the refusal
  names it. It waits for a workspace check (SD-028 section 8).
- Only Python hooks reach the port. Every call from a job is `no_person`.
- Giving someone access does not admit them: a person who is not on the host's roster still cannot sign in.
- A listing stops at 1,000 entries with `truncated`. One invocation may make 10 calls and read 500 entries.
