<!-- provider: batten.secrets.databricks -->
<!-- store: A Databricks secret scope, read through a client you supply -->
<!-- evidence: Ran on the dev workspace: from an App's service principal and from the operator's machine -->
<!-- helix:publish audience=developer page=provider-secrets-databricks kind=reference voice=onboarding budget=250 reviewed=2026-12-30/evaluator-providers-3/dec7363832dabbe0 -->
<!-- helix:source packages/batten/src/batten/secrets/databricks.py sha256:e709277bdb9f63fa -->
<!-- helix:source docs/helix/guide/developer/secrets-and-egress.md sha256:aaf3d0896eb3931f -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-028-secrets.md sha256:92b8fd0456b6e1a3 -->

# batten.secrets.databricks

`DatabricksScopeSource(scope, get)` reads secret values from one Databricks secret scope for `batten.secrets/1`. Batten imports no SDK: the caller supplies the `get` function.

## Configuration

`DatabricksScopeSource(scope: str, get: Callable[[str, str], str | None])`. `get(scope, key)` returns the value or `None`. A scope name outside `[A-Za-z0-9_.@-]{1,128}` raises `ValueError`; a key outside `[A-Za-z0-9_.-]{1,128}` reads as `None` without calling `get`. The operator binds purposes to keys with `SecretsBinding`, as for any source.

The supplied `get` must turn the SDK's `ResourceDoesNotExist` into `None`. Databricks raises the same NotFound for a missing scope and a missing key, so a `get` that maps NotFound to `None` hides a misnamed scope.

## Minimal example

```python
from batten.secrets.databricks import DatabricksScopeSource

def get(scope: str, key: str) -> str | None:
    try:
        return client.secrets.get_secret(scope, key).value
    except ResourceDoesNotExist:
        return None

source = DatabricksScopeSource("app-secrets", get)
```

Here `client` is a `WorkspaceClient` and `ResourceDoesNotExist` comes from the SDK. Pass `source` to `SecretsBinding` or `create_secrets`.

## Local testing

Pass a plain function over a dictionary as `get`. The provider holds no state of its own. Tests are in `tests/secrets`. [batten.secrets.file](provider-secrets-file.md) is the local stand-in.

## Known limits

- Ran through the SDK (`secrets.get_secret`) on the dev workspace (2026-12-09). An App's service principal read a scope secret that its secret resource granted, and the value matched the one injected as an environment variable.
- The operator's machine also ran a read, a missing key and a deleted key (`scripts/workspace_data_plane.py --run`).
- It has not run with `dbutils.secrets.get`.
- Cloudflare sources are covered by capability composition tests only. A managed Workers binding is unqualified.
