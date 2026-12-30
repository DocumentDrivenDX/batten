<!-- provider: batten.ontology.arras -->
<!-- store: An Arras session in the same process (the Databricks path calls an Arras host over HTTP) -->
<!-- evidence: Tested against Arras-shaped stand-ins; the HTTP path against a fake Arras host; no live Arras -->
<!-- helix:publish audience=developer page=provider-ontology-arras kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-2/dc2f91b1d227c45c -->
<!-- helix:source packages/batten/src/batten/ontology/arras.py sha256:69438cec59606806 -->
<!-- helix:source docs/helix/guide/developer/ontology.md sha256:0c0f75e2db833ae8 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-019-ontology.md sha256:8da416745c36985f -->

# batten.ontology.arras

`ArrasBackend` adapts an [Arras](https://github.com/DocumentDrivenDX/arras) session to `batten.ontology/1`: declared-only
reads and actions, where every read states which backend served it, at what position and with what consistency. The adapter
imports no Arras module, so Arras is not a dependency of Batten.

## Configuration

`ArrasBackend(session_for)` takes a function you own that maps an `Actor` to that person's Arras session. Batten's
`Actor` carries no token, so the host supplies the mapping and the person's own credential. Batten keeps no service identity
and caches nothing. The application declares `modules`, `actions` and `consistency`.

On Databricks, the operator binds `batten.ontology.arras_http.ArrasHttpBackend` through `ontology_binding(...)`
(`batten.hosting.databricks._ontology`). Its keys are `host` (one DNS name), `base_path`, `credential_header`,
`credential_scheme`, `gateway_secret`, `actions` (declared slug to `module/action`), `timeout_ms`, `read_retries`,
`max_in_flight`, `require_invoke_key` and `max_rows`.

## Minimal example

```python
from batten.capabilities import HostCapabilities, OntologyBindingConfig
from batten.ontology.arras import ArrasBackend

capabilities = HostCapabilities(
    host, observations,
    {"ontology": {"modules": ["shop"], "actions": ["place-order"], "consistency": "latest"}},
    ontology=OntologyBindingConfig(ArrasBackend(session_for)),
)
```

In a hook: `rows = await context.ontology().read("shop", "select id, total from Order", limit=20)`.

## Local testing

`tests/runtime/test_ontology.py` runs the adapter against stand-ins that mimic Arras's attribute and error names.
`tests/ontology/test_arras_http.py` and `tests/local/test_databricks_ontology.py` use a fake Arras host that implements
exactly the wire the client reads.

## Known limits

- Not tested against a running Arras: its in-memory adapter needs a Weft wheel this repository does not install.
- On Databricks, no Arras host exists to call. Arras ships no production server, and Batten's reference host is decided
  (SD-008) and not built. Whether the Apps proxy forwards the person header is not established.
- No person token, no call: background jobs get `permission_denied`. Invocations need a key and are never retried.
- `limit` is at most 100 on the HTTP provider.
- Arras has no adapter over Batten's tables, so relational and ontology data are separate stores. A durable Arras backend
  waits on Arras's own Truss pin.
