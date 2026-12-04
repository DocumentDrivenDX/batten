---
ddx:
  id: ADR-019
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-025
      kind: informed_by
    - id: CONTRACT-029
      kind: informed_by
---

# ADR-019: The headless browser sandbox is a disposable container behind a resolving proxy

**Status**: Proposed. Design only: no provider code exists.

## Problem

`batten.browser/1` (CONTRACT-025) enforces approval, limits, uniform refusals and output
checks, but it asks the operator for a `Sandbox` (`render`, `kill`) and a proxy. Until one
exists and passes the conformance catalogue (`batten.browser.conformance`), nothing renders
and the capability cannot be called shipped. This record chooses what that provider is.

## Decision

1. **One render, one container.** `render(job)` starts a new rootless OCI container from a
   pinned browser image (headless Chromium, image digest recorded in the source's
   `sandbox` field), with a tmpfs profile directory, a read-only root filesystem, no
   mounted volumes, no environment beyond the job's viewport and URL, all capabilities
   dropped, the default seccomp profile, cgroup memory and CPU limits taken from the
   job's `memory_bytes` and `wall_clock_ms`, and a process limit. The output file is
   copied out through the runtime's API, then the container is removed. `kill(job_id)` is
   `remove --force` on the container named by the job ID; it is safe to call twice.
2. **The only route out is the proxy.** The container joins an internal network with no
   gateway. The proxy is the single address on that network. Chromium is started with
   that proxy and `--proxy-bypass-list=<-loopback>`, and DNS is not available to the
   container, so a name is only ever resolved by the proxy.
3. **The proxy resolves, checks and pins.** For each request (navigation, redirect, iframe,
   image, script, WebSocket) the proxy: matches the host against the job's `hosts`, resolves
   the name itself, refuses unless every answer is a public unicast address (not
   loopback, private, link-local, metadata, multicast, or an IPv4-mapped form of those),
   and connects to the address it checked rather than resolving again. That defeats DNS
   rebinding and numeric-address spellings. It counts requests against the job's `requests`
   ceiling and refuses `file:`, `data:` and non-HTTPS schemes. Any refusal is reported to the
   host as `Refused`, which the client turns into the uniform `egress_refused`.
4. **Per-job identity at the proxy.** The host gives the proxy a one-time job token naming
   the allowed hosts; the container receives it only as proxy credentials. A render can
   therefore not widen its own hosts, and a token is useless once the job ends.
5. **Two provider shapes, one protocol.** Locally the provider drives Docker or Podman
   through its CLI or socket. On Databricks Apps a container cannot be started from the
   app, so the provider is a client to an operator-run render service that implements the
   same two calls over HTTPS and applies the same container rules; Batten never holds
   its credentials in the manifest. Both are admitted by the operator through
   `SourceBinding.backend`.
6. **Qualification is a test, not a claim.** The provider's integration test runs every
   `CASES` entry against a real container and proxy with a local fixture web server and
   asserts `unqualified(results) == []`. A capability moves to `shipped` only when that
   test exists in CI and passes.

## Why we chose this

### Over a browser in the host process

A renderer bug would run with the host's credentials, files and network. A container per
render makes compromise disposable and keeps secrets and the ledger out of reach.

### Over a long-lived shared browser

Cookies, caches and a warmed process leak between renders (the "read another render's
cache" case). Start-up cost is accepted: renders are rate limited anyway.

### Over filtering inside the browser

Chromium flags and extensions can be bypassed by a page or a renderer exploit. The network
boundary has to sit outside the process it constrains.

### Over a hosted browser API from a third party

It would send approved page content to another vendor and put an unreviewed party in the
isolation chain. It remains a valid operator choice behind the same two calls, because the
conformance test applies to it too.

## Consequences

- A container runtime is a new operational dependency for any host that wants rendering; the
  local host without one reports `capability_unavailable`.
- The proxy is security-critical code and gets its own tests: numeric spellings, mixed
  A/AAAA answers, redirects across hosts, rebinding between check and connect.
- Image provenance matters: the source records the image digest; updating the browser is an
  operator re-approval, not a silent change.
- Rendering stays offline of the manifest: no application-supplied HTML (CONTRACT-025 v1).

## Open questions

- Podman, Docker or both for the first local provider (rootless Podman avoids a root daemon;
  Docker is more common on developer machines).
- Whether the render service for Databricks ships in this repository or only as a documented
  protocol.
- A proxy written in Python (stdlib asyncio, easy to test) or an existing one (Squid,
  mitmproxy) configured by Batten.

## Not decided here

Output post-processing (PDF flattening, image re-encoding), scripted interaction and login
flows. They are version 2 of CONTRACT-025.
