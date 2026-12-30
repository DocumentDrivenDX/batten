<!-- provider: batten.asgi -->
<!-- store: In-process session table; people come from the host's configuration -->
<!-- evidence: Unit and browser tests; loopback development identities only -->
<!-- helix:publish audience=developer page=provider-asgi kind=reference voice=onboarding budget=250 reviewed=2026-12-30/evaluator-providers-1/436b7a20fb59cc48 -->
<!-- helix:source packages/batten/src/batten/asgi/__init__.py sha256:6856998a12be1f10 -->
<!-- helix:source docs/helix/guide/developer/hosting.md sha256:9885bddec831e851 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->

# batten.asgi

On the local host, `batten.asgi` serves the `batten.identity/1` capability. `LocalIdentities` maps a signed-in
fixture person to an actor, and the host allows or refuses each operation for that actor. It also holds the
loopback operation transport and the app registry.

## Configuration

`LocalIdentities(people, *, max_sessions, ttl_seconds, roles=())` takes the people the application declares.
Both limits must be finite and positive. Each person's `roles` must be a list of names declared in
`LocalApplication.roles`; an undeclared role is refused. The local host fills the limits from
`LocalSettings.max_sessions` and `LocalSettings.session_ttl_seconds`.

| Setting | Where | Meaning |
|---|---|---|
| `people` | `LocalApplication` | Fixture people, each with a profile, roles and operations |
| `roles` | `LocalApplication` | The role names `people` may hold |
| `max_sessions` | `LocalSettings` | Most sessions held at once |
| `session_ttl_seconds` | `LocalSettings` | How long a session lasts |

## Minimal example

```python
LocalApplication(
    ...,
    people={
        "ana": {"profile": {"name": "Ana"}, "operations": ["find"]},
        "ben": {"profile": {"name": "Ben"}, "operations": ["find"]},
    },
)
```

The host sets the `batten_local` cookie when a person signs in. `local.identities.revoke(subject)` ends that
person's open session streams at the next event or heartbeat, and stops a turn of theirs that is running.

## Local testing

This provider is the local stand-in for identity. Tests sign in each fixture person and check the refusals:
`tests/asgi`, `tests/identity` and `tests/runtime/test_host.py`. The approval desk example signs in as Alex and
Blake. Use fabricated people only.

## Known limits

- Loopback development identities only. They are not production authentication, and a local configuration is
  not evidence of deployed identity behavior.
- Groups and group claims exist on the Databricks host only.

See [batten.hosting.databricks.identity](provider-hosting-databricks-identity.md) for the deployed host.
