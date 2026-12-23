# Headless browser

`batten.browser` implements `batten.browser/1`
([CONTRACT-025](../../02-design/contracts/CONTRACT-025-headless-browser.md)): render an
operator-approved page to PNG or PDF with bounded time and size. It is designed for an
application whose author you do not trust, so a manifest only *asks* and the operator
*approves* each source by binding it.

**Not planned for hosts.**
[SD-037](../../02-design/solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md) bars
headless Chromium from hosts, so `batten.chromium` is to be removed from them and no host is
to serve a render with it. How an application gets a rendered page without a browser on the
host is not decided. The rest of this guide describes the code that still ships.

**Both hosts use one provider: `batten.chromium`**, `chrome-headless-shell` driven over the
DevTools protocol on a pipe, with request limiting as the boundary. It is qualified on macOS and,
with supplied libraries, on x86-64 Ubuntu 22.04 in a Databricks App (see "Qualify a sandbox"). The
Databricks host builds it from an operator binding (see "On Databricks"); no host has yet served a
render there. Request limiting does not contain a renderer exploit (CONTRACT-025
"Residual risk").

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

## The Chromium provider (local host)

```python
from batten.chromium import ChromiumConfig, SourceConfig

LocalApplication(..., browser=ChromiumConfig(
    {"brand": SourceConfig(sandbox=ID, hosts=("brand.example.com/public",), approved_by="ops")},
    binary=Path("/opt/batten/chrome-headless-shell/chrome-headless-shell"),
    sha256="<64 hex>",
))
```

- **The binary is pinned.** `sha256` (or the digest recorded in `batten/chromium/pins.json`, which
  holds linux64 159.0.8154.59 from the App run and placeholders elsewhere until a build is chosen)
  must match the file or nothing renders. Batten downloads nothing. The host never reads the
  environment for the path or the digest.
- **A binding cannot lie about the binary.** The provider computes `sandbox`
  (`chrome-headless-shell/<version>/<sha256 prefix>/sandbox`), `profile` (`renderer-v1`) and `proxy`
  (`inproc-connect-v1`); the host refuses to start (`unknown_source`) when a source says otherwise or when
  the browser's own sandbox cannot start. An operator who accepts running without it writes the
  same sandbox string with `+nosandbox` appended, which is the approval ADR-019 asks for.
- **Three layers, all of which must agree.** Chromium's resolver rules; a per-job loopback proxy that
  allows `CONNECT host:443` to approved hosts only, resolves once, requires every answer to be a public
  address (the Azure wire server and metadata ranges are denied explicitly; embedded IPv4 deny
  checks cover IPv4-mapped, 6to4 and well-known NAT64 `64:ff9b::/96` forms, while site-specific
  NAT64 translation requires operator deny entries or deployment network controls) and connects to the checked
  address; and a DevTools interceptor that checks scheme, method (GET, HEAD, OPTIONS), host, port, path
  prefix and the request count for every request, including redirects and out-of-process frames.
- **Refused outright in version 1:** WebSockets, workers (the Fetch domain cannot be enabled on them, so
  their requests cannot be checked), dialogs, downloads, popups and any navigation to a scheme other
  than `https`.
- **The browser's environment is empty:** only `HOME` and `TMPDIR` (a fresh profile and a directory
  removed afterwards) and `LANG`, so no host secret reaches Chromium.
- **Memory is a watchdog, not `RLIMIT_AS`:** Chromium reserves huge address ranges. A process-tree
  poll (`ps`) kills the group on resident memory, process count or disk use; `RLIMIT_CPU` and
  `RLIMIT_FSIZE` are kernel backstops. A poll can miss a fast burst, so the claim is bounded damage.
- **WebSocket refusal is detection, not prevention:** the handshake is not paused, so bytes can reach an
  approved host before the job is killed.
- **Same-user reads of the host's environment:** on Linux the provider sets `PR_SET_DUMPABLE` to 0 on the host
  so `/proc/<pid>/environ` is unreadable to the browser's user; macOS has no `/proc` but this does not stop a
  same-user process reading the environment there. The browser runs as the host's own user and a renderer
  exploit is not contained. The child's `oom_score_adj` is 1000, and `memory_budget_bytes` bounds concurrency
  times the memory ceiling.

## On Databricks

The deployed host admits a `browser` declaration when the operator passes
`DatabricksBindings(browser=BrowserOperator(ChromiumConfig(...), allow_nosandbox=False))`
(`batten.hosting.databricks._browser`). The `ChromiumConfig` is the same one the local host takes,
and the host builds it with `build_browser_binding` before it serves, so a wrong binding stops the
start. What is different on a deployed host:

- **`own_hosts` is required.** Name the app's own hosts so the browser cannot be pointed at its
  platform's login surface. `own_hosts(os.environ)` reads `DATABRICKS_HOST` and
  `DATABRICKS_APP_URL`; call it in your operator code, the host does not read the environment.
- **The child environment is scrubbed.** The app's `DATABRICKS_CLIENT_SECRET` and every other
  variable stay in the host; Chromium gets `HOME`, `TMPDIR` and `LANG`. The host process also sets
  `PR_SET_DUMPABLE` to 0, so a same-user child cannot read `/proc/<host pid>/environ`. A renderer
  exploit still runs as the app's user (CONTRACT-025 "Residual risk").
- **Running without the browser sandbox is an approved state, not a default.** The sandbox needs user
  namespaces or a setuid helper, which an Apps container may not allow. Run
  `scripts/probes/browser_probe.py` first (below). If `with_sandbox.started` is false and
  `without_sandbox.started` is true, append `+nosandbox` to the source's sandbox string *and* set
  `allow_nosandbox=True`. The host refuses to start with one and not the other, and writes the audit
  frame `browser:sandbox-off:<source>` (approver included) each time it builds the binding. Refusal
  alerts are written as `browser:alert:<source>`.
- **The binary is supplied and pinned by the operator.** Put `chrome-headless-shell` and its
  libraries in the app bundle (or fetch them in your own start-up step) and give `binary`, the
  archive-independent `sha256` of the executable and, when the image lacks shared libraries,
  `libraries` (an `LD_LIBRARY_PATH`). Batten downloads nothing.
  `libraries` is one string, passed unchanged as `LD_LIBRARY_PATH` into the browser's scrubbed
  environment (the host process and the launcher keep `LANG` only), so it must name directories
  of already-unpacked `.so` files that the app user can read; it is not pinned, so the start-up
  step that unpacks them must check each file's sha256 first. Nothing here shows an App reading a
  Unity Catalog volume as a file path (volume access is the Files API with a grant), so the
  smallest mechanism that needs no new grant is a start-up step that fetches the
  files from an allowed URL, checks them and unpacks them with `dpkg-deb -x` (present in the
  Ubuntu image) into a private directory before the host builds the binding. This ran in a
  Databricks App on 2026-12-10 (the host's start-up self-check now passes `libraries` too); see
  `scripts/probes/browser_files.json` for the 19 files that worked there.
- **Rates are per instance.** The throttle is in memory, so a horizontally scaled app allows
  `instances * per_minute` renders; the concurrency cap is per instance too.
- **Killed browsers leave zombies.** An App's PID 1 does not reap reparented orphans, so each
  killed render leaves a few zombie processes behind (about 40 after one conformance run); a
  long-lived App accumulates them until the container's pid limit is hit. Not built: a reaping
  init process or subreaper for the App container.

`scripts/probes/browser_probe.py` is the operator-run probe (profile `ashlar-dev`, a short-lived
`batten-test-browser-*` app; run on 2026-12-10, see docs/services.json for what it found). It deploys a stdlib app that starts the browser
with and without its sandbox under a scrubbed environment and reports exit codes, missing libraries,
temp space, `/proc`, pid and memory limits, user-namespace settings and outbound access to one host.
`tests/lab/test_lab_browser_databricks.py` runs the lab browser test through the Databricks
binding builder against a real browser (nightly, `-m integration`).

## Qualify a sandbox

`batten.browser.conformance.CASES` lists the adversarial pages: loopback and private addresses,
the metadata address, IPv6 loopback, a decimal-encoded address, a DNS rebind, a redirect to an
internal host, blocked iframe, image and script subresources, `file:` and `data:` navigation,
reads of the environment, filesystem and another render's cache, a page that never finishes, one
that allocates without bound, one that forks, an oversized screenshot, and eleven more: a
WebSocket, WebRTC over UDP, `http:`, a non-443 port, a write method, a path-prefix escape, an error
page that must not be returned as output, a loopback port the browser would reach directly, `blob:`
navigation, a popup and a worker. Serve them, render each through your provider, record the outcome
(`refused`, `killed`, `contained` where the page rendered but reached nothing, or `unavailable` for a
failed main frame) and call `conformance.unqualified(results)`. Only an empty list qualifies.

`python -m batten.chromium.qualify BINARY` runs all of them against a loopback HTTPS fixture with a
fake resolver and a tripwire server that must see zero connections; the memory and fork cases use a
stub binary because a page cannot fork. It needs the `openssl` command. The real-browser cases are
integration tests (`pytest -m integration tests/chromium tests/lab`).

## Not built

A host serving a render in a Databricks App (the provider's binding and conformance catalogue
qualified there on 2026-12-10, but no host process rendered). Reaping of killed browser processes
in a container whose PID 1 does not; pins for linux-arm64 and macOS. Operator-wide limits beyond
the concurrency cap, scripted interaction, login flows, and application-supplied HTML are out of
version 1. Attestation of a third-party rendering service is open. The reaper removes only the job
directories of dead hosts; the browser exits when the host's pipe closes.
