---
ddx:
  id: SD-041
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: ADR-024
      kind: informed_by
---

# SD-041: The Databricks host answers OPTIONS itself, with no data

**Status**: Accepted, by the owner, 2026-12-25, with the optional cross-origin policy kept. It
changes no host lock file and no digest table.

## 1. The question

The Databricks Apps proxy handles a request in two ways. It authenticates a person's request
and adds identity headers. It passes an anonymous `OPTIONS` request to the App as it is, on any
path, and returns the App's response with its body. This was observed on a workspace.

An App must therefore be safe against an anonymous `OPTIONS` to every path, from its own code
and not from the proxy. An application framework is not: one that sends `OPTIONS` to the `GET`
handler, or that has a catch-all route, gives data to someone who never signed in.

In the embedded shape the application is the ASGI root and its routes are its own. Batten's gate
refuses an anonymous request of any method, `OPTIONS` included, but only when it is the first code
to see the request. Nothing makes it so: an application that adds a middleware after the gate, or
wraps the application, puts its own code in front of the gate, and that code is the exposure.
What the gate does for an `OPTIONS` that reaches it is also not what is wanted: it writes an
audit row for the refusal and answers with a body.

What is asked:

1. An anonymous `OPTIONS` to any route of a deployed App answers `204` with an empty body, and
   no handler of the application or of `batten.api` runs.
2. The operator may declare a cross-origin policy. Without one there is none. With one, a
   preflight from a named origin is answered by Batten, and still never reaches the application.
3. The answers are counted in the audit without a row per request.
4. An application cannot start without the layer that gives (1).

## 2. What exists today

Paths are in `packages/batten-local/src/batten/`.

- **The embedded host.** `EmbeddedHost.gate` (`hosting/databricks/embedded.py`) is a Starlette
  middleware the application adds, "last, so that it runs first". It answers `/healthz` and
  otherwise sends every request to `RequestGate` (`_gate.py`), which refuses a request with no
  admitted person (403, one `identity:refused` row, at most ten a minute for a reason) and then
  calls the application. `open()` refuses to run unless `gate` was called.
- **What that does not cover.** The check proves only that `gate` was called, not that it is
  first. An application that adds another middleware after `gate`, wraps the application in its
  own ASGI layer, or runs its own server, puts code in front of the gate. That code sees the
  anonymous `OPTIONS` first. Starlette's own `CORSMiddleware` answers a preflight itself and
  passes the other `OPTIONS` requests on, and any middleware that routes `OPTIONS` to the
  application's handlers gives the application's data away.
- **The standalone host** (`__main__.create_app`) and the prepared host (`prepared.create_app`)
  put `RequestGate` first, and Batten owns every route with a method list. An anonymous
  `OPTIONS` already ends at the gate, with a 403 and an audit row. Neither has a catch-all.
- **The local host** (`asgi.create_app`) has a loopback guard in front of its routes. It
  refuses a client that is not loopback, a wrong `Host` and a non-`GET` with a foreign
  `Origin`, and then reaches the routes. An `OPTIONS` from the UI's own origin reaches them.
- **Audit.** `IngressDenials` (`asgi/_denials.py`) writes `identity:refused` rows, at most ten
  a minute for each reason, and the next row says how many it dropped.

## 3. The design

### 3.1 One layer, `OptionsAnswer`

`batten.asgi.OptionsAnswer` is an ASGI layer in the portable package, so the Databricks hosts
and the local host run one implementation. For an HTTP request whose method is `OPTIONS` it
sends `204`, `cache-control: no-store` and an empty body, and calls nothing. Every other request
and every other scope type (lifespan, WebSocket) passes through unchanged. It does not look at
the path or at who the caller is, so a signed-in person's `OPTIONS` gets the same answer. No
Batten route and no known application route needs `OPTIONS`, because the host's own gate
refuses every cross-origin write.

### 3.2 Where it sits, and why it cannot be skipped

The answer must be the outermost layer, so that nothing of the application runs before it.

- **Embedded host.** `EmbeddedHost.front(app)` returns the application wrapped in
  `OptionsAnswer`. `EmbeddedHost.serve(app)` calls it, so the application changes nothing in
  the usual start (`batten.serve(app)`). An application that runs its own server passes
  `batten.front(app)` to it.
- **The host refuses to open without it.** `open()` already refuses when `gate` was not
  called. It now also refuses when the lifespan startup did not pass through the object
  `front` returned. `OptionsAnswer` records that when it sees the lifespan scope. Both checks
  run in the application's lifespan, before the first request is served, so an application
  that does not use `front` does not start: it stays unserved and fails closed, because the
  proxy returns its error page.
- **What this does not stop.** An application can still put a layer outside `front(app)` on
  purpose, by wrapping the result again. That is the application's own code subverting its host
  and is the same case as an application that does not call `open()`. The host's guarantee is
  that no accidental order, no `add_middleware` after `gate` and no forgotten wrapper, lets an
  application start without the layer in front. The smallest change that does this is the
  lifespan check, and it is what this slice adds. An application that adds middleware after
  the gate does start: its middleware sits inside `front`, so it never sees an `OPTIONS`.
- **Standalone and prepared hosts.** Batten builds these applications itself, so the layer is
  added as the last middleware, after `RequestGate`, with `add_middleware`. No application code
  sits in front of it.
- **Liveness.** `/healthz` stays inside the gate layer. The Databricks proxy answers it before
  the App in any case (hosting guide, "Health").

### 3.3 The optional cross-origin policy

Off unless the operator declares it. The operator names the origins in the App's environment, and
nothing else can: there is no constructor argument and no application setting.

- `BATTEN_CORS_ORIGINS`: a comma-separated list of exact origins, `https://name[:port]`. A
  wildcard, `null`, an `http` origin, a path and an empty list are refused, and a bad value
  stops the host at start.

With a policy:

- **A preflight** is an `OPTIONS` with an `Origin` in the list, an `Access-Control-Request-Method`
  of `GET` or `HEAD`, and in `Access-Control-Request-Headers` only `content-type` and
  `traceparent`. It gets `204`, an empty body, `access-control-allow-origin` with that origin,
  `access-control-allow-methods: GET, HEAD`, the requested headers in
  `access-control-allow-headers`, a ten-minute `access-control-max-age` and `vary: origin`.
- **Any other `OPTIONS`** (an unlisted origin, another method, another header, or no request
  method) gets the plain `204`, with `vary: origin` and no `access-control-*` header, so the
  browser refuses the call.
- **A response to another request** whose `Origin` is listed carries `access-control-allow-origin`
  with that origin. Every response carries `vary: origin`, listed or not, so a cache cannot hand
  one origin another's answer. Without these headers a browser rejects the answer, and the
  preflight alone would do nothing.
- **Credentials are never allowed.** `access-control-allow-credentials` is never sent, so a
  browser does not send the person's cookie on a cross-origin call. Behind the Apps proxy such a
  call arrives without a signed-in person and the gate refuses it. The policy therefore lets a
  listed origin read only what needs no sign-in, which is nothing today. This is the safe default,
  and the owner may overrule it; allowing credentials needs a run
  on a workspace showing that the proxy's session cookie is sent on a cross-site request at all.
- **Reads only.** The gate requires `Origin` to be the App's own for every method but `GET` and
  `HEAD` (`RequestGate.refusal`), and the policy does not change that. It cannot open a
  cross-origin write.
- **No application code runs for any of these answers.** The reply is Batten's own.

The policy applies on every host that has the layer: the embedded, standalone and prepared
Databricks hosts, and the local host and its registry, which read the same variable.

### 3.4 What is counted

Each answered `OPTIONS` adds one to a counter in the layer. The layer writes one audit row for
a window of 60 seconds, not one for each request: operation `ingress:options`, status
`answered`, actor `unauthenticated`, and the attributes `answered` (the count) and
`window_seconds`. A flood therefore writes at most one row a minute, and 100 000 requests are
one row that says 100 000.

- The row is written by the first `OPTIONS` after the window ended, and when the embedded host
  closes or drains, so a stopped host writes the count it holds. `window_seconds` runs from the
  first answer to the write, so after an idle hour it says an hour. An idle host writes nothing.
- Before the host is open, or when the audit cannot be written, the count stays in memory and
  goes out with the next row; if the write fails, the count of that window is dropped, as an
  `IngressDenials` row is. Counting never makes a request fail.
- The row uses the host's own log (`started.log` on the embedded host), so it is exported
  with the rest of the audit (CONTRACT-001).

### 3.5 The local host

The same layer is added to the local host, **on by default**. Reasons: one code path, so what is tested for Databricks is what runs locally;
the local UI and its API are one origin and never send a preflight, so nothing legitimate
changes; and a local application with `additional_routes` can have the same catch-all. The
effect is that an `OPTIONS` from a foreign origin or a non-loopback client now gets `204`
and no body, and not the guard's 403. The guard still refuses every other method. The registry (`create_registry`) has no log, so
it counts and never writes a row.

## 4. Slices

1. `OptionsAnswer`, the embedded host's `front` and its lifespan check, the standalone and
   prepared hosts, the local host, the counter and the tests. **Built.**
2. The hosting guide, the example applications and the changelog. **Built.**
3. A run on a workspace, as a throwaway App, before and after. Its result is in the pull
   request and not in this record.

## 5. What an application must change

- An application that starts with `batten.serve(app)`: nothing.
- An application that runs its own server: pass `batten.front(app)` to the server instead of
  `app`. Without it, `open()` refuses and the application does not start.
- An application that routes `OPTIONS` itself: it no longer receives any.

## 6. Decisions

| Question | Decision |
| --- | --- |
| Is one counter row a window enough? | Yes. A row for each request would let anonymous callers fill the audit. The count is exact; the row comes with the next `OPTIONS` or when the host closes. |
| Is a cross-origin policy built? | Yes. The owner was asked only whether to keep an optional policy and said to keep it. That it is off by default, takes exact https origins only, serves reads only and never allows credentials are the design's own choices. It has not been run on a workspace. |
| Do the standalone and prepared hosts get it? | Yes, for one answer on every Databricks host. Their gate already refuses anonymous callers; they now answer `204`, with no row for each request. |
