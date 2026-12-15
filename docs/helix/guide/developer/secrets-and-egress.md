# Secrets and outbound calls

`batten.secrets` and `batten.network.egress` ship in `novirhyza-batten`. They implement
the capabilities `batten.secrets/1` ([CONTRACT-028](../../02-design/contracts/CONTRACT-028-secrets.md))
and `batten.network.egress/1` ([CONTRACT-029](../../02-design/contracts/CONTRACT-029-network-egress.md)).
`batten.capabilities.HostCapabilities` wires them into a host: it admits an application's
declared settings against operator bindings, and issues a context per invocation (see
"In a host"). Reading those settings from a host profile file is not built.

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
caps = Caps(
    timeout_ms=5000,
    approved_hosts=frozenset({"api.example.com"}),
    secret_hosts={"crm-api": frozenset({"api.example.com"})},
)
egress = create_egress(specs, HttpsTransport(), caps, secrets=secrets)
reply = await egress.connection("crm").request("GET", "/v1/items", query={"q": "open"})
```

The host adds the credential as a bearer token. The application supplies a path, never a
host, and cannot set `Authorization`, `Cookie`, `Host` or framing headers. The transport
uses TLS on port 443 and never follows a redirect; a redirect to another host is refused.
Declared limits can lower the host's timeout and response-size caps, never raise them.
A declaration only requests a host. `Caps.approved_hosts` is empty by default, so nothing is
reachable until the operator names the host, and `Caps.secret_hosts` maps each secret purpose
to the hosts that may receive it. Admission refuses a host that is not approved and a secret
whose purpose is not paired with the connection's host, so a declaration cannot aim a bound
secret at a server of its own choosing.

### Call a service as the signed-in person

A connection may carry the person's own token in place of a secret:

```json
{"id": "crm", "host": "crm.example.com", "methods": ["GET"],
 "auth": {"person": {"audience": "crm"}}}
```

The audience is a name. On the Databricks host the operator says how to get a token for it:

```python
from batten.hosting.databricks._egress import PersonExchange, egress_binding

async def crm_token(forwarded: str) -> str | None:
    ...   # trade the person's Databricks token at your identity provider; None if it has none

DatabricksBindings(
    egress=egress_binding(),
    person_exchange=PersonExchange({"crm": crm_token}, workspace="my-workspace.example.com"),
)
```

The audience `databricks-workspace` needs no exchange. It sends the forwarded token itself, to the
host named in `workspace` only. The ledger asks for `egress/person/<audience>@<host>` as well as
the host, and a credential needs two approvers.

A call with nobody signed in, such as a job's, or with no token for the audience, is refused as
`permission_denied` and nothing is sent. It never uses a secret or the application's own identity
instead. The local host has no source of these tokens, so it refuses a release that declares one
unless you give `EgressBinding` a `person` of your own.

## In a host

```python
from batten.capabilities import EgressBinding, HostCapabilities, SecretsBinding

capabilities = HostCapabilities(
    host,                      # batten.runtime.Host: answers scope_active(scope)
    observations,              # required audit capture
    {"secrets": [...], "connections": [...]},   # the application's declared settings
    secrets=SecretsBinding({"crm-api": "crm-token"}, FileSecretSource(Path("/run/secrets"))),
    egress=EgressBinding(HttpsTransport(), caps),
)
context = capabilities.context(scope)       # one per invocation scope
token = await context.secrets().resolve("crm-api")
reply = await context.egress().connection("crm").request("GET", "/v1/items")
```

Construction fails at admission with `capability_unavailable` when a required purpose has
no binding, a connection needs credentials without a secrets binding, or connections are
declared without an egress binding. Unknown setting keys and invalid shapes are refused.

Every resolution and call is checked against the scope's lease: after the scope closes,
drains or passes its deadline, both are refused as `permission_denied` before any source
is read or request sent. Each resolution and call is written through the host's required
capture as `secret:<purpose>` or `egress:<connection>` with the method and status. A
failed capture fails the call. Values, URLs, headers and bodies are never captured.

### Hooks

A hook is Python that runs around an admitted operation with that call's context:

```python
async def fetch_items(call, context, proceed):
    reply = await context.egress().connection("crm").request("GET", "/v1/items")
    return await proceed()          # or return your own OperationOutcome

LocalApplication(..., hooks={"approvals.list": fetch_items})
```

A hook may also pass `proceed` inputs it worked out, in place of the caller's:
`await proceed({**call.inputs, "stored_at": key})`. The call keeps its key, actor and
phase, and the wrapped execution checks the new inputs exactly as it checks a caller's
(they must be transport data, or the outcome is `invalid`). A retry with the same key
must work out the same inputs: an execution with receipts treats different inputs
under one key as a conflict.

`with_hooks(execution, hooks, capabilities)` does the same for any host. Operations with no
hook run unchanged. A hook for a call with no scope is refused as `no_scope` and never
runs. Both hosts' HTTP routes open a scope for the signed-in person around each call when
the application has hooks (`Host.invoke_scoped`); `create_app(..., scoped=True)` does the
same for an ASGI app of your own. The host has already admitted the call, checked identity and opened audit, and still
applies its timeout. Hooks cannot wrap an execution that implements the request-scoped
selected protocol; `with_hooks` raises `TypeError` for it.

### Profile files

`load_profile([base.json, site.json])` merges ordered JSON layers (later wins) into
bindings; errors name the field, never a value:

```json
{
  "secrets": {"directory": "/run/secrets", "purposes": {"crm-api": "crm-token"}},
  "egress": {
    "timeout_ms": 5000,
    "response_bytes": 1048576,
    "approved_hosts": ["api.example.com"],
    "secret_hosts": {"crm-api": ["api.example.com"]}
  }
}
```

An approved host name must resolve to public addresses: the transport refuses a name whose
DNS answer is private, loopback, link-local (such as the cloud metadata address) or an
IPv4-mapped form of one, and connects to the address it checked. To call a service on your
own network from a local host, set `"allow_private_hosts": true` under `egress`; metadata
addresses stay refused. One `timeout_ms` deadline covers the whole request, and the
time it takes to get a person's token when the connection uses one; a POST that times
out after it was sent has an unknown outcome, and the caller decides whether to repeat it.

### On Databricks

`batten.hosting.databricks._egress.egress_binding()` builds the binding (only `timeout_ms` and
`response_bytes`); approved hosts and secret pairing come from ledger grants alone, and there
is no way to allow private addresses. The workspace's serverless network policy is a second
allowlist that Batten cannot see: a ledger-approved host that the policy blocks fails as
`egress_failed`, and the attempt shows in `system.access.outbound_network`. Tested with fakes
only; not yet run on a workspace.

Use `"databricks_scope": "<scope>"` instead of `directory`, and pass
`databricks_get=lambda scope, key: ...` (for example `dbutils.secrets.get`), to read a
Databricks secret scope. `batten.secrets.databricks` imports no Databricks library.

`LocalRuntime` builds one from `LocalApplication.capability_settings`, `.secrets` and
`.egress`, and exposes it as `runtime.capabilities`.

## Not built

A tested Databricks workspace client, a proxy mode, and hooks in the approval
desk (none uses them yet).
