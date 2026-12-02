# Secrets and outbound calls

`batten.secrets` and `batten.network.egress` ship in `novirhyza-batten`. They implement
the capabilities `batten.secrets/1` ([CONTRACT-014](../../02-design/contracts/CONTRACT-014-secrets.md))
and `batten.network.egress/1` ([CONTRACT-015](../../02-design/contracts/CONTRACT-015-network-egress.md)).
The host profile wiring that would bind them from a requirement is not built; today a host
composes them in code, as below.

## Secrets

An application declares purposes, and the host binds each purpose to a key in a source.
The application never sees a path, a vault or a value outside the call that reveals it.

```python
from pathlib import Path
from batten.secrets import create_secrets, parse_requirements
from batten.secrets.file import FileSecretSource

requirements = parse_requirements(
    [{"purpose": "crm-api", "description": "Token for the CRM API"}]
)
secrets = create_secrets(
    requirements, {"crm-api": "crm-token"}, FileSecretSource(Path("/run/secrets"))
)
token = await secrets.resolve("crm-api")   # a Secret; str(), repr() and pickle hide it
value = token.reveal()
```

An undeclared purpose is refused without reading the source. A missing or unreadable
value reports the purpose only. A required purpose with no binding refuses admission.
`FileSecretSource` reads one file per key inside its directory and refuses keys that
escape it. Other sources implement `SecretSource.read(key)`.

## Outbound calls

```python
from batten.network.egress import Caps, create_egress, parse_connections
from batten.network.egress.https import HttpsTransport

specs = parse_connections([{
    "id": "crm",
    "host": "api.example.com",
    "methods": ["GET"],
    "auth": {"secret": {"purpose": "crm-api"}},
}])
egress = create_egress(specs, HttpsTransport(), Caps(timeout_ms=5000), secrets=secrets)
reply = await egress.connection("crm").request("GET", "/v1/items", query={"q": "open"})
```

The host adds the credential as a bearer token. The application supplies a path, never a
host, and cannot set `Authorization`, `Cookie`, `Host` or framing headers. The transport
uses TLS on port 443 and never follows a redirect; a redirect to another host is refused.
Declared limits can lower the host's timeout and response-size caps, never raise them.
`Caps(approved_hosts=...)` lets an operator refuse a declared host at admission.

## Not built

Requirement parsing from a host profile, a Databricks secret-scope source, private-network
targets, and audit wiring into `batten.runtime` (the `authority` hooks take any object
with the documented methods).
