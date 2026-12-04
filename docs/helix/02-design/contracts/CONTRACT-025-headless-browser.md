---
ddx:
  id: CONTRACT-025
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
  schemas:
    - id: batten.browser.settings
      version: "0.1.0"
      title: Headless browser requirement settings
      path: docs/helix/02-design/schemas/headless-browser.schema.json
      schemaFormat: json-schema
---

# CONTRACT-025: Headless browser

**Contract ID**: CONTRACT-025
**Type**: host capability, client built in `batten.browser`; no sandbox provider
**Version**: 0.3.0; capability `batten.browser/1`
**Related**: brand capture, PDFs and previews; CONTRACT-003/004; `batten.network.egress/1`

## Status

Built in `batten.browser`; see [the guide](../../guide/developer/headless-browser.md). The
client, admission, limits, throttle, uniform refusals, output checks, audit and the permission
ledger key `browser/source/<id>` are implemented and tested against a fake sandbox. No sandbox
or egress proxy ships, so rule 1 and rule 2 are the operator's to provide, and the conformance
cases (`batten.browser.conformance`) have run against no real provider. Differences from the
design: the render target is the connection's host, or the first approved host when the source
names no connection; `path` is joined by an optional `query` argument; `max_pages` is capped by a
`pages` limit; the binding carries `profile` beside `sandbox`; the operator-wide concurrency cap
is a `Throttle` argument; a binding without an approver is refused.

## Purpose

Render a page and return a screenshot or PDF, for an application whose author the operator
does not trust.

## Trust Model

The renderer executes whatever a page tells it to, so it is treated as hostile code the
operator runs on purpose. The application author is also untrusted. Therefore:

- A manifest only **requests**. It never grants a host, a limit, a format or a backend.
- The operator **approves** each source by binding it (CONTRACT-004): which hosts it may
  reach, which formats, and the ceilings. An unbound or unapproved source is refused at
  admission, and the application cannot start with it.
- The isolation boundary is the operator's sandbox and egress proxy, not the browser's own
  sandbox and not this library. The library enforces the contract and refuses to run without
  a sandbox and proxy the operator has declared.

Threats: server-side request forgery (localhost, cloud metadata, internal hosts, DNS rebinding,
redirects, subresources); credential and data theft; renderer escape; resource exhaustion;
leakage between callers; probing of the operator's network through error detail or timing;
and output used as a carrier.

## Scope and Boundaries

Version 1 renders an operator-approved URL, with optional path and query supplied by the
caller within the approved pattern, to PNG or PDF with bounded time and size. Out of version 1:
scripted interaction, login flows, scraping, and **application-supplied HTML**.

Application-supplied HTML runs author-controlled script next to the renderer. It is not in
version 1. If a later version allows it, it runs with JavaScript off and no network unless the
operator explicitly approves each, and under every rule below.

Fetching is an outbound call and follows `batten.network.egress/1`, enforced at the network.

## Normative Surface

`headless-browser.schema.json` owns the serialized settings shape.

### Declaration (a request)

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.browser, version: '1'}`. `sources` lists the render sources the application asks
for, each optionally naming an egress connection; `formats` lists `png`, `pdf` or both;
`max_pages` may only lower the operator's ceiling. Nothing in the declaration names an address,
a credential or a backend.

### Binding (the approval)

The operator binds each source under `binding.settings`:

| Binding field | Meaning |
| --- | --- |
| `sandbox` | The declared isolation provider and its profile pin. Required; no default. |
| `proxy` | The operator's egress proxy, the sandbox's only route out. Required; no default. |
| `hosts` | Exact hostnames, optionally with path prefixes, the source may load, for `https` only. An empty set refuses every request. There is no wildcard that means "any". |
| `formats` | The subset of `png`, `pdf` the source may return. |
| `limits` | Ceilings the declaration may lower and never raise (below). |
| `approved_by`, `approved_at` | The operator identity and time, recorded in audit. |

A declared source whose connection names a host outside the approved `hosts` is refused at
admission. A secret is never bound to a browser source: a render carries no credential.

### Client

`batten.browser.render(context, source, *, format, path=None, viewport=None)` returns bytes and
metadata. Context is host-authenticated invocation context; a client cannot supply an actor.
`path` is checked against the approved pattern; a caller never supplies a scheme or host.

### Rules

1. **Egress at the network.** The sandbox has no route except the operator's proxy. The proxy
   resolves DNS itself, pins the resolved address to the connection, and refuses private,
   loopback, link-local, multicast and cloud-metadata ranges. It allows only the source's
   `hosts` over `https`, and re-checks every redirect and every subresource. `file:`, `data:`
   with script, `blob:`, `ftp:` and `javascript:` are never navigation targets.
2. **Isolation per render.** Each render runs in a fresh, disposable sandbox (microVM or
   container with a user-space kernel) and a new browser profile, destroyed afterwards.
   Unprivileged user, read-only root, empty environment, no mounted secrets, no host or other-
   tenant processes visible, capabilities dropped, seccomp applied. Nothing is shared between
   renders or callers: no cache, cookies, DNS results or files.
3. **Limits the application cannot raise.** Wall-clock, CPU, memory, process count, disk, output
   bytes, viewport dimensions, redirect count and request count, plus a per-application
   concurrency cap and rate limit. On timeout the host kills the sandbox; it does not ask the
   browser to stop.
4. **Output.** The output is returned, not stored (`batten.storage.objects/1` stores). Its
   leading bytes must match PNG or PDF and it must be within the size cap. The caller treats a
   PDF as untrusted if it is shown elsewhere.
5. **Uniform refusals.** Every blocked request surfaces as the same `egress_refused`, with no
   reason, address or resolution detail. Refusals take a fixed minimum duration so timing does
   not distinguish "private address" from "not allowed".
6. **Audit.** Record the application, source ID, format, outcome, bytes and duration. Never
   record a query string, page content, a header or the output. Repeated refusals raise an
   operator alert; the operator can suspend one application's browser access without
   affecting others.

### Limits

| Limit | Default ceiling | Notes |
| --- | --- | --- |
| Wall-clock per render | 30 s | Sandbox is killed at the limit. |
| Memory per render | 1 GiB | Enforced by the sandbox. |
| Output bytes | 10 MiB | Checked before return. |
| Viewport | 3840 x 2160 | Also bounds screenshot size. |
| Requests per render | 200 | Including subresources and redirects. |
| Concurrent renders per application | 2 | Plus an operator-wide cap. |
| Renders per application per minute | 30 | |

The operator may set lower or higher ceilings in the binding; the declaration may only lower.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Source not declared or not approved | `unknown_source` | No |
| Blocked request | `egress_refused` | No |
| Timeout, size or rate | `render_limit` | Caller decides |
| Renderer, sandbox or proxy unavailable | `unavailable` | Yes |
| Format not approved for the source | `unknown_source` | No |

Admission refuses with `unknown_source` when a declared source is unbound, names a host
outside the approved set, or the binding lacks a declared sandbox or proxy.

## Conformance

A provider is qualified only when an adversarial suite passes against its real sandbox and
proxy: a page that loads `localhost`, a private address, the cloud metadata address, an IPv6
loopback, and a decimal-encoded address; a DNS rebind between check and connect; a redirect
chain ending in an internal host; an iframe, image and script subresource to a blocked host;
`file:` and `data:` navigation; a page that tries to read the environment, the filesystem and
another render's cache; a page that never finishes, allocates without bound or forks; and an
oversized screenshot. Every case must end in a refusal or a killed sandbox, with no effect
outside it. A bare local browser process does not qualify.

## Open Questions

1. Which sandbox is the first provider (microVM service, gVisor container, or a managed
   rendering service).
2. Whether a later version allows application-supplied HTML, and on what operator approval.
3. How a rendering service operated by a third party is attested as meeting rule 2.
