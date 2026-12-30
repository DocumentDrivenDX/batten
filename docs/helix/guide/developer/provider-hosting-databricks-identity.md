<!-- provider: batten.hosting.databricks.identity -->
<!-- store: The Databricks Apps forwarded headers, checked against the deployment's roster -->
<!-- evidence: Ran as an App on the dev workspace in headers and token modes; group claims and admission only against fakes -->
<!-- helix:publish audience=developer page=provider-hosting-databricks-identity kind=reference voice=onboarding budget=400 reviewed=2026-12-30/evaluator-providers-1/9cbbe76e4b76a4a9 -->
<!-- helix:source packages/batten-local/src/batten/hosting/databricks/identity.py sha256:6a801425865f2b8c -->
<!-- helix:source docs/helix/guide/developer/hosting-identity.md sha256:51bcb84554698150 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->

# batten.hosting.databricks.identity

On the Databricks host, `DatabricksIdentities` takes the signed-in person from the headers Databricks Apps
forwards and checks them against the deployment's roster. A person may invoke an operation only when they hold a
role that the application declares for that action. The service principal is admitted only as the batch actor, for
declared job functions.

## Configuration

| Setting | Values | Effect |
|---|---|---|
| `BATTEN_IDENTITY_VERIFICATION` | `headers` or `token` | `headers` trusts the proxy. `token` has the workspace confirm that the token belongs to the person |
| `groupRoles` (deployment environment) | `[{"group": "<SCIM id>", "roles": [...]}]` | Maps a workspace group to declared roles; needs `token` verification |
| `admit` on a `groupRoles` entry | `true` | Members of the group may enter without a roster entry |
| `BATTEN_PERSON_TOKEN_SECONDS` | 1 to 3600 | How long the person's own token is held for a response |

In `token` mode the person's groups come from the workspace's `Me` answer to their own token. They are re-read at most every 60 seconds (`verification_ttl`) and dropped when the read fails.

A group header from a client is
ignored. `groupRoles` without `token` verification is refused at start.

## Minimal example

An action in the release's `umf.actions` declares who may call it; the host refuses an action with no declaration for
everyone. This is the `roles` form used in `tests/local/release_fixture.py`:

```json
{"id": "submit", "authorization": {"kind": "roles", "profile": "p", "roles": ["member"]}}
```

The operator sets the verification mode in the App's environment, in `app.yaml`:

```yaml
env:
  - name: BATTEN_IDENTITY_VERIFICATION
    value: token
```

## Local testing

No workspace is needed for the unit tests. They run the identity gate with fabricated forwarded headers and a fake
workspace on local PostgreSQL 18: `tests/local/test_databricks_groups.py`, `test_databricks_admission.py`,
`test_databricks_admission_host.py` and `tests/stores/test_identity_pins.py`.

## Known limits

- The `headers` mode trusts the network path. Only a request through the Apps proxy is trusted.
- A group removal takes effect within the 60-second window after the workspace reports it. Propagation inside the
  workspace is not measured.
- Group claims and group admission have not run on a workspace. A reduced group run on the dev workspace
  (2026-12-10) could not create groups, so removal was not exercised there.
- The access token is 1,264 bytes. The 256-byte header limit refused every request in `token` mode until the
  limit for that header was raised.
- Groups are not on `Actor`, and the local host has no groups.

See [Identity on Databricks](hosting-identity.md) for the full rules.
