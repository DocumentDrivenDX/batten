# Headless browser

`batten.browser` implements `batten.browser/1`
([CONTRACT-025](../../02-design/contracts/CONTRACT-025-headless-browser.md)): render an
operator-approved page to PNG or PDF with bounded time and size. It is designed for an
application whose author you do not trust, so a manifest only *asks* and the operator
*approves* each source by binding it.

**Nothing renders until a provider exists.** Batten ships the client, the admission rules,
the limits and a conformance catalogue. It does not ship a browser provider or its request filters.
Until a provider passes the conformance cases against a real browser, treat the capability as
enforced but unqualified. Request limiting is the boundary; it does not contain a renderer
exploit (CONTRACT-025 "Residual risk").

## Declare

```python
settings = {"browser": {
    "sources": [{"id": "brand", "connection": "brand-site"}],
    "formats": ["png"],
    "max_pages": 3,
}}
```

A declaration names no address, credential or backend. `connection` optionally names a declared
egress connection whose host the source renders; without one the source renders the first
approved host. `max_pages` can only lower the operator's ceiling.

## Use

```python
from batten.browser import source

page = await source(context, "brand").render(
    format="png", path="/logo", query={"w": "800"}, viewport=(1280, 800)
)
page.data, page.content_type, page.duration_ms
```

- **The caller never supplies a scheme or a host.** `path` must start with one `/`, hold no
  `..`, backslash, fragment, query marker, control character or encoded dot, slash or
  backslash, and stay inside the approved path prefix. Anything else is `invalid_request`.
- **Output is returned, not stored.** Its first bytes must match the format and it must fit the
  byte cap. Treat a PDF as untrusted if it is shown elsewhere.
- Calls are audited as `browser:render:<source>` with format, outcome, bytes, duration and the
  approver, and never the path, query, page content or output.

## Bind (host)

```python
from batten.browser import Limits, SourceBinding
from batten.capabilities import BrowserBindingConfig, HostCapabilities

approval = SourceBinding(
    my_sandbox,                       # your provider; see below
    sandbox="gvisor", profile="renderer-2026-12",
    proxy="egress-proxy.internal:3128",
    hosts=("brand.example.com", "docs.example.com/public"),
    approved_by="ops",
    formats=frozenset({"png"}),
    limits=Limits(wall_clock_ms=20_000),
)
HostCapabilities(gate, capture, settings, browser=BrowserBindingConfig({"brand": approval}))
```

`LocalApplication.browser` carries the binding in the local host. The host refuses to start
(`unknown_source`) when a declared source is unbound, has no sandbox, profile, proxy or
approver, lists a host that is not a public-looking DNS name (IP literals in any encoding,
`localhost`, single labels and local-only suffixes are refused, and there are no wildcards),
names a connection whose host is not approved, or names a connection that carries a secret. A
render never carries a credential.

A sandbox implements `batten.browser.Sandbox`: `render(job)` returns the bytes or raises
`Refused` when any request was blocked, and `kill(job_id)` destroys the sandbox. The host calls
`kill` on timeout and never asks the browser to stop.

## Limits and refusals

| Limit | Default |
| --- | --- |
| Wall clock per render | 30 s, then the host kills the sandbox (`render_limit`) |
| Memory | 1 GiB, enforced by the sandbox |
| Output bytes | 10 MiB |
| Viewport | 3840 x 2160 |
| Requests per render | 200 |
| Pages | 20 |
| Concurrent renders per source | 2, plus an operator-wide cap of 8 |
| Renders per source per minute | 30 |

Every blocked request is the same `egress_refused`, with no reason, address or resolution
detail, after a fixed minimum duration so timing does not separate a private address from a
disallowed one. Five refusals in a minute call the operator's alert. `Throttle.suspend(source)`
stops one source without touching the others.

## Permissions

Each source is a request, `browser/source/<id>`, in the permission ledger (risk class
`external`), and every render checks the ledger, so revoking the grant stops the next render.

## Qualify a sandbox

`batten.browser.conformance.CASES` lists the adversarial pages: loopback and private addresses,
the metadata address, IPv6 loopback, a decimal-encoded address, a DNS rebind, a redirect to an
internal host, blocked iframe, image and script subresources, `file:` and `data:` navigation,
reads of the environment, filesystem and another render's cache, a page that never finishes, one
that allocates without bound, one that forks, and an oversized screenshot. Serve them, render
each through your provider, record `refused` or `killed`, and call
`conformance.unqualified(results)`. Only an empty list qualifies.

## Not built

No sandbox or egress proxy provider, so the conformance cases have not run against anything.
The proposed design runs the browser as a child of the host, because a Databricks app has no
container runtime, and makes request limiting the boundary: resolver rules, an in-process proxy
and per-request interception. It does not contain a renderer exploit (ADR-019, proposed, no
code; CONTRACT-025 "Residual risk").
Operator-wide limits beyond the concurrency cap, scripted interaction, login flows, and
application-supplied HTML are out of version 1. Attestation of a third-party rendering service
is open.
