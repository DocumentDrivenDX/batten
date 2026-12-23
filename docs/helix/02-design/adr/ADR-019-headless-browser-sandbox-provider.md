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

# ADR-019: The headless browser runs where Batten runs, and request limiting is the boundary

**Status**: Superseded for hosts by
[SD-037](../solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md), which bars headless
Chromium from hosts: no host starts a browser process. The provider this record designs
(`batten.chromium`) ships and is to be removed from hosts. How an application gets a rendered
page without a browser on the host is not decided. The text below is the design as it stood.

**Before SD-037**: Proposed. Design only: no provider code exists.

An earlier draft of this record chose a disposable container per render behind a proxy on a
separate network. It is withdrawn: a Databricks app cannot start containers or build
networks, and the services must be implemented on Databricks. This record replaces it.

## Problem

`batten.browser/1` (CONTRACT-025) enforces approval, limits, uniform refusals and output
checks and asks the operator for a `Sandbox` (`render`, `kill`). The browser has to run in
the same place as the host: a Databricks app's own process tree, or the local host. There is
no second machine, container runtime or network to hide it behind. The boundary therefore has
to be the set of requests the browser is allowed to make.

## Decision

1. **A browser child process owned by the host.** `render(job)` starts a pinned headless
   Chromium as a child of the host process, with a fresh temporary profile directory, a
   working directory inside it, an empty environment (nothing inherited, so no tokens),
   its own process group, and resource limits (address space, CPU time, file size, process
   count). `kill(job_id)` kills the whole group; the host calls it on timeout. The profile is
   deleted afterwards. Nothing is shared between renders.
2. **Three request filters that must all agree.** A request is made only if every layer
   allows it:
   1. *Name resolution in the browser.* Chromium is started with a host-resolver rule that
      maps every name to nothing except the job's approved hosts, so it cannot look up
      anything else.
   2. *A loopback forward proxy inside the host process*, with a one-time per-job
      credential. The proxy resolves each name itself, refuses unless every answer is a
      public unicast address (not loopback, private, link-local, metadata, multicast, or an
      IPv4-mapped form of those), connects to the address it checked rather than resolving
      again (defeating rebinding), refuses non-HTTPS targets, and counts requests against
      the job's `requests` ceiling. It tunnels HTTPS and so sees host and port, not paths.
   3. *Request interception through the browser's debugging protocol.* Every request
      (navigation, redirect, frame, image, script, worker, WebSocket) is paused and checked
      in the host against the job's approved hosts, scheme, and path prefixes, and counted.
      `file:`, `data:`, `blob:`, `ftp:`, `javascript:` and non-HTTPS URLs are never allowed.
   Any refusal is reported as `Refused`, which the client turns into the uniform
   `egress_refused`.
3. **Path prefixes apply to every request on a host that has one.** An approved entry is a
   host with an optional prefix. A page that needs assets from a second host or path needs
   that entry approved too; there is no "same site" allowance.
4. **Operator approval is where the trust decision is made.** The application author supplies
   no HTML, scheme, host or script (version 1); the page content comes from hosts the
   operator approved. Approving a source is accepting that those hosts' content will run in
   the browser. The binding's `sandbox` field names the pinned browser build and launcher;
   `proxy` names the in-process filter. Both stay required so a binding says what it relies on.
5. **The same code locally and on Databricks.** The provider is stdlib asyncio plus a browser
   binary; it needs no service beyond the host. Where the browser binary comes from on
   Databricks Apps (bundled with the app or installed at build) is not yet verified.
6. **Qualification is a test, not a claim.** An integration test starts the real browser and
   proxy against a local fixture web server and runs every conformance case, asserting
   `unqualified(results) == []`. Address cases use an injectable resolver so the fixture can
   stand in for a public host; the proxy's address policy is tested separately without it.
   The capability moves to `shipped` only when that test runs in CI and passes.

## What this does not protect against

Request limiting stops a page from reaching internal hosts, the cloud metadata address, other
tenants or unapproved sites. It does not contain a renderer exploit. A compromised browser
runs as the host's operating-system user and can read what that user can read, including the
host process's environment (on Databricks Apps, the app's own credentials) through the
filesystem, and can attack local services. The mitigations are partial:

- a pinned browser build that is updated promptly;
- the browser's own sandbox, if the platform's kernel settings allow it (unverified on
  Databricks Apps; if it must run without it, the operator is told in the approval);
- an empty child environment and a temporary profile, which stop ordinary page behavior but
  not a same-user process reading its parent's memory or `/proc`;
- approved hosts chosen as hosts the operator is willing to execute.

CONTRACT-025's earlier statement that a bare local browser process does not qualify is
withdrawn for this reason; the contract now records this residual risk instead.

## Why we chose this

### Over a container or microVM per render

It is not available on a Databricks app, and the services must run there.

### Over a remote render service

It would put an unreviewed party and a second deployment in the isolation chain, which the
requirement to run where Batten runs rules out. It remains possible as another operator
`Sandbox` behind the same two calls, qualified by the same test.

### Over filtering only in the browser

Chromium flags alone can be bypassed by a page. The proxy and the interception check are
separate code paths, so one mistake does not open a request.

### Over a proxy alone

A CONNECT proxy cannot see paths, so a path prefix could not be enforced.

## Consequences

- The proxy and the interception check are security-critical and get adversarial tests:
  numeric spellings, mixed A/AAAA answers, redirects across hosts, rebinding between check and
  connect, and subresources on a blocked host.
- The first provider's integration test needs a browser binary in CI; it joins the nightly
  native job rather than the default `check` job.
- Each render pays process start-up; rendering is rate limited anyway.

## Amendments from the first provider

`batten.chromium` (local host) settled these:

1. **Memory is a watchdog, not address space.** V8 and Chromium reserve huge virtual ranges, so `RLIMIT_AS` stops
   the launch. A poll of the process tree kills the group on resident memory, process count or disk use;
   `RLIMIT_CPU` and `RLIMIT_FSIZE` stay as kernel backstops. `RLIMIT_NPROC` counts the whole OS user, so it is not set.
2. **WebSockets and workers are refused in version 1.** The debugging protocol's Fetch domain does not pause a
   WebSocket handshake and cannot be enabled on a worker, so their paths and methods cannot be checked.
3. **Chrome for Testing `chrome-headless-shell`, driven directly over a pipe** answers the browser choice. The
   binary is pinned by sha256; a binding's `sandbox`, `profile` and `proxy` strings are computed by the provider and
   the host refuses to start when they differ. Running without the browser's own sandbox is an operator-approved
   state written as the sandbox string plus `+nosandbox`.
4. **The Azure wire server (168.63.129.16) is an explicit address deny**; it is public-looking, so `is_global` accepts it.

## Open questions

- Which browser: Chromium headless shell driven directly over the debugging protocol, or a
  library. The choice must not add a dynamic loader (boundary rule).
- How the browser binary reaches a Databricks app, and whether the app's compute permits the
  browser's own sandbox.
- Whether the in-process proxy shares the host's event loop or runs in a thread.

## Not decided here

Output post-processing, scripted interaction and login flows. They are version 2 of
CONTRACT-025.
