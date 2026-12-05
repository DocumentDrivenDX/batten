# Ontology access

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

## Not built

The adapter is tested against stand-ins that mimic Arras's attribute and error names, not
against a running Arras: its in-memory adapter needs a Weft wheel this repository does not
install. Arras has no adapter over Batten's tables, so relational and ontology data are
separate stores. Graph storage over Truss (`batten.data.graph/1`) is not integrated.
