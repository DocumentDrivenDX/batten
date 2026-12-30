<!-- provider: batten.network.egress.https -->
<!-- store: The Python standard library's HTTPS client, on port 443 -->
<!-- evidence: Local tests; a Databricks App completed a probe request to a public host -->
<!-- helix:publish audience=developer page=provider-network-egress-https kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-2/f14d7d49e1db4818 -->
<!-- helix:source packages/batten/src/batten/network/egress/https.py sha256:a68fb9ab542a2a73 -->
<!-- helix:source docs/helix/guide/developer/secrets-and-egress.md sha256:aaf3d0896eb3931f -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-029-network-egress.md sha256:3194aafa2d349375 -->

# batten.network.egress.https

`HttpsTransport` is the transport behind `batten.network.egress/1`. An application calls another service's API over a declared set of hosts. The application supplies a path, never a host.

## Configuration

`HttpsTransport(*, allow_private_hosts=False, resolver=..., policy=None, connect=..., wrap=..., max_concurrent=8, public_concurrent=4)`.

The operator sets `Caps(timeout_ms, approved_hosts, secret_hosts)`. `approved_hosts` is empty by default, so nothing is reachable until the operator names a host. `secret_hosts` maps each secret purpose to the hosts that may receive it. A declaration can lower the timeout and response-size caps and never raise them.

## Minimal example

```python
from batten.network.egress import Caps, create_egress, parse_connections
from batten.network.egress.https import HttpsTransport

specs = parse_connections([{"id": "crm", "host": "api.example.com", "methods": ["GET"],
                            "auth": {"secret": {"purpose": "crm-api"}}}])
caps = Caps(timeout_ms=5000, approved_hosts=frozenset({"api.example.com"}),
            secret_hosts={"crm-api": frozenset({"api.example.com"})})
egress = create_egress(specs, HttpsTransport(), caps, secrets=secrets)
reply = await egress.connection("crm").request("GET", "/v1/items", query={"q": "open"})
```

## Local testing

`HttpsTransport` takes a `resolver`, `connect` and `wrap` function, so a test can resolve names to a local fixture. Set `allow_private_hosts=True` on the local host to reach loopback. Tests are in `tests/network`.

## Known limits

- The name is resolved once, and every answer must pass the address policy. Private, loopback, link-local and metadata addresses are refused after resolution.
- TLS uses port 443 and verifies the certificate against the approved host name. The transport never follows a redirect.
- It has no proxy or workspace-policy awareness.
- A connection that carries the signed-in person's own token works on the Databricks host only, with an exchange the operator supplies. It was tested with fakes.
- The public-fetch connection is tested with fakes. Its rate is counted per process, and only Python hooks can call `fetch`.
- A Databricks App ran a probe request to a public host. The deployment declared no egress, so the host's own egress binding was not exercised.
