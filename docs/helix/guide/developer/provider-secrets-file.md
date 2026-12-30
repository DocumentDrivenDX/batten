<!-- provider: batten.secrets.file -->
<!-- store: One file per key in a directory the host chooses -->
<!-- evidence: Local tests -->
<!-- helix:publish audience=developer page=provider-secrets-file kind=reference voice=onboarding budget=200 reviewed=2026-12-30/evaluator-providers-3/b821780aaf61576e -->
<!-- helix:source packages/batten/src/batten/secrets/file.py sha256:216bdf50a0105004 -->
<!-- helix:source docs/helix/guide/developer/secrets-and-egress.md sha256:aaf3d0896eb3931f -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-028-secrets.md sha256:92b8fd0456b6e1a3 -->

# batten.secrets.file

`FileSecretSource` is the local provider of `batten.secrets/1`. An application declares a purpose, such as `crm-api`. The host binds each purpose to a key, and the application never sees a path, a vault or a value outside the call that reveals it.

## Configuration

`FileSecretSource(directory)` reads one file per key inside that directory. A key matches `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$` and may not contain `..`. A key that escapes the directory resolves to `None`. The reader strips trailing line breaks and decodes UTF-8.

The operator binds purposes with `SecretsBinding({"crm-api": "crm-token"}, source)`.

## Minimal example

```python
from pathlib import Path
from batten.secrets import create_secrets, parse_requirements
from batten.secrets.file import FileSecretSource

requirements = parse_requirements([{"purpose": "crm-api", "description": "Token for the CRM API"}])
secrets = create_secrets(requirements, {"crm-api": "crm-token"}, FileSecretSource(Path("/run/secrets")))
value = (await secrets.resolve("crm-api")).reveal()
```

`str()`, `repr()` and pickle on the returned `Secret` hide the value. An undeclared purpose is refused without reading the source.

## Local testing

Write fabricated values into a temporary directory and point `FileSecretSource` at it. This provider is the stand-in for [batten.secrets.databricks](provider-secrets-databricks.md). Tests are in `tests/secrets`.

## Known limits

- A missing or unreadable value reports the purpose only, never the key or path.
- A required purpose with no binding refuses admission.
- A key containing an unusual character resolves to `None` rather than raising.
- Reading secrets from a host profile file is not built. The operator binds them in code.
