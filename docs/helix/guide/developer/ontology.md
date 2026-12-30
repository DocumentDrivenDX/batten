# Ontology access

Providers: [`batten.ontology.arras`](provider-ontology-arras.md). This page is the guide to using the capability; each provider page is the reference for its constructor, settings and limits.

`batten.ontology` implements `batten.ontology/1`
([CONTRACT-019](../../02-design/contracts/CONTRACT-019-ontology.md)): declared-only reads and
actions over an ontology, where every read says which backend served it, at what position
and with what consistency. `batten.ontology.arras` adapts an
[Arras](https://github.com/DocumentDrivenDX/arras) session to it. The adapter imports no
Arras module, so Arras is not a dependency of Batten.

## Declare and bind

```python
from batten.capabilities import HostCapabilities, OntologyBindingConfig
from batten.ontology.arras import ArrasBackend

def session_for(actor):          # you own this: map the person to their Arras session
    return arras.session(principal_for(actor))   # Arras `Principal` needs that person's token

capabilities = HostCapabilities(
    host, observations,
    {"ontology": {"modules": ["shop"], "actions": ["place-order"], "consistency": "latest"}},
    ontology=OntologyBindingConfig(ArrasBackend(session_for)),
)
```

Batten's `Actor` carries no token, so the host supplies the mapping from an actor to an
Arras `Principal` with that person's own credential. Batten keeps no service identity and
caches nothing.

## Use it in a hook

```python
async def orders(call, context, proceed):
    rows = await context.ontology().read("shop", "select id, total from Order", limit=20)
    print(rows.served_by, rows.position, rows.consistency)
    receipt = await context.ontology().invoke("place-order", {"sku": "A1"}, key="req-1")
    return await proceed()
```

Only declared modules and actions are reachable; anything else is `unknown_ontology_item`
before the backend is called. `limit` is 1 to 1000 and `consistency` is `latest` or `bulk`.
Arras errors map to `permission_denied`, `invalid_request`, `precondition_failed` or
`unavailable`, and no statement text, row or token appears in an error or the audit.
Each call is audited as `ontology:read:<module>` or `ontology:invoke:<action>` (the latter
as a mutation) and is refused once the invocation's scope is closed.

## On Databricks: an Arras host over HTTP

A Databricks app cannot embed Arras without a per-person backend credential, so the deployed
host reaches Arras over its operator surface (`POST /query`,
`POST /actions/{module}/{action}/invoke`) with `batten.ontology.arras_http.ArrasHttpBackend`,
through the egress `Transport` (TLS 443, no redirects, the public-address policy on). The
operator binds it in code the host runs:

```python
from batten.hosting.databricks._ontology import ontology_binding

binding = ontology_binding(
    {
        "host": "arras-demo.example.com",         # one DNS name; no port, wildcard, IP or scheme
        "base_path": "/api/operate",              # where the Arras host mounts its operator app
        "credential_header": "x-arras-person",    # the person's token; "authorization" if no gateway
        "credential_scheme": "",                  # "Bearer" by default; empty sends the raw value
        "gateway_secret": "arras-gateway",        # key in the secrets source; omit without a gateway
        "actions": {"place-order": "shop/place_order"},   # declared slug -> module/action
    },
    credentials=identities.credentials,           # DatabricksIdentities.credentials
    transport=egress.transport,
    secrets=secret_source,
)
DatabricksBindings(ledger, ontology=binding, ...)
```

Rules that differ from the in-process adapter:

- **Two credentials.** The app's gateway bearer (a Databricks OAuth token read from the secret
  named by `gateway_secret`) goes in `Authorization`, so the person's forwarded user token goes in
  the second header, `credential_header`. Without a gateway the person's token uses
  `Authorization`.
- **No person token, no call.** Background jobs and any request with no forwarded token get
  `permission_denied` and nothing is sent; there is no fallback to a service identity.
- **Actions are mapped by the operator.** Arras addresses an action by module and name; a declared
  slug with no entry in `actions` is `unknown_ontology_item`.
- **Invocations need a key** (`require_invoke_key`, default true) and are never retried; a timeout
  after sending leaves the effect unknown and audits as `unavailable`. Reads retry once on 429, 503
  or a connect failure.
- **`limit` is at most 100** on this provider (`max_rows`); a larger request is sent as `max_rows`
  and the result says `truncated`.
- **Permission gating** is the same ledger as everywhere: `ontology/read/<module>` and
  `ontology/invoke/<action>` must be approved, and a revoked grant stops the next call.
- Any other answer is `unavailable`: a redirect (for example to workspace sign-in), a body that is
  not JSON, a read that does not state its backend and position. The error never carries the
  statement, a row, a token, a header or Arras's own message.

### What the Arras host must meet

Nobody in this repository builds or runs the Arras host yet; Batten owns a reference host
(decided, SD-008), which must provide:

1. A deployed ASGI app (a Databricks App or any HTTPS host on port 443 with a public address) that
   mounts `arras.operate.create_app(arras, principal_for_request=...)` under `base_path`.
2. `principal_for_request` that authenticates the person from the header named by
   `credential_header` and builds that person's `Principal` with their own backend credential;
   it must not accept an identity header from the Batten app as a person.
3. When it is a Databricks App behind workspace sign-in: the Batten app's service principal can
   reach it (CAN USE), the Apps proxy passes the person header, and the person token it receives is
   one the host can use. These three are unconfirmed until a workspace run.
4. The wire the client reads: `/query` answers `{columns:[{name}], rows, truncated,
   freshness:{backend, asOf, consistency}}`; `/actions/{module}/{action}/invoke` answers the
   receipt counts, `token`, `replayed` and optionally `group`; errors carry `error.type` and a
   status (400, 401, 403, 404, 409, 413, 422, 429, 5xx). The tests in `tests/ontology` use a fake
   that implements exactly this.
5. A durable backend is not available until Arras on Truss runs on Lakebase, which waits for
   Arras's own Truss pin (Batten's Truss graph installs on Lakebase 18.7 with an explicit platform-grantee setting, see the graph guide); with the in-memory
   backend the data does not survive a restart.

## Not built

The in-process adapter is tested against stand-ins that mimic Arras's attribute and error names, not
against a running Arras: its in-memory adapter needs a Weft wheel this repository does not
install. Arras has no adapter over Batten's tables, so relational and ontology data are
separate stores. Graph storage over Truss (`batten.data.graph/1`) is not integrated. The Databricks path is tested against a fake Arras host and has not run on a workspace.
