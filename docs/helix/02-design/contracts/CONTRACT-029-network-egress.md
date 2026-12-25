---
ddx:
  id: CONTRACT-029
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-028
      kind: informed_by
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
  schemas:
    - id: batten.network.egress.values
      version: "0.2.0"
      title: Batten network egress connection
      path: docs/helix/02-design/schemas/network-egress.schema.json
      schemaFormat: json-schema
---

# CONTRACT-029: Network egress

**Contract ID**: CONTRACT-029
**Type**: host capability, built in `batten.network.egress` and wired by `HostCapabilities`
**Version**: 0.2.0; capability `batten.network.egress/1`
**Related**: CONTRACT-003/004/028

## Status

Built in `batten.network.egress`; see [the guide](../../guide/developer/secrets-and-egress.md).
Differences from the design: a declaration only *requests* a host. The host refuses every
connection whose host the operator has not approved (`Caps.approved_hosts`, empty by default), and
sends a secret only to hosts the operator pairs with its purpose (`Caps.secret_hosts`). With a
permission ledger bound (CONTRACT-027), both come from approved grants, a granted method set narrows
the connection, and each request asks the ledger again, so revoking a host or a pairing stops the
next request. Only HTTPS over the standard library is provided.

The address rule: the host resolves an approved name once, and every answer must be a public
unicast address. Private, loopback, link-local (cloud metadata included), CGNAT, unique-local,
unspecified, multicast and reserved answers, and IPv4-mapped, 6to4, Teredo and well-known
NAT64 (`64:ff9b::/96`) forms of them, are refused as `egress_refused` before any connection.
Public-only egress also rejects the whole local-use NAT64 prefix (`64:ff9b:1::/48`), while the
chromium embedded IPv4 deny check handles only the well-known NAT64 prefix (`64:ff9b::/96`), and
site-specific NAT64 translation prefixes require deployment network controls. The Azure platform address `168.63.129.16` is refused as well, in both
policies. One bad answer
refuses the name. The socket goes to the checked address and TLS still verifies the certificate against
the approved name, so a changed DNS answer between check and connect cannot be used. The
refusal carries no address. The rule is on by default on every host. A local operator may set
`allow_private_hosts` in the profile, which lets private, loopback and link-local answers
through (never the metadata addresses, unspecified, multicast or reserved ones); a deployed
Databricks host has no such setting. The public-fetch connection (below) is the one exception
to the one-approved-host rule, and it can never use `allow_private_hosts`. One deadline (`timeout_ms`) covers name resolution, connect, handshake,
request, headers and body; passing it is `egress_limit`. For a connection that carries a person's
token it also covers recording the call and getting that token, and when no time is left nothing is
sent. A malformed or truncated reply is
`egress_failed`. Egress uses its own bounded thread pools. A deployed host refuses to start with an
egress transport that does not report the public-address policy.

On Databricks the host passes the same transport. Approved hosts and secret pairing come only
from ledger grants. The workspace's serverless network policy is a second, independent allowlist
that Batten cannot read or change: a host approved in the ledger but blocked there fails as
`egress_failed`. Whether a deployed app reaches the public internet through an address the rule
accepts has not been run on a workspace. Neither has the public-fetch connection.

## Purpose

Let an application call another service's HTTP API over a declared, reviewable set of
connections, with the host enforcing where it may go. The rules come from the UX
Builder Studio's `umf.connect` 0.1, which defines the declarative connector shape.
This contract is the runtime capability; it does not define that shape.

## Scope and Boundaries

Version 1 is outbound HTTPS requests from a server-side application hook. Inbound
calls, webhooks, WebSockets, raw sockets, proxies, and any non-HTTP protocol are
outside version 1.

## Normative Surface

`schemas/network-egress.schema.json` owns the serialized shapes.

### Declaration

Place a list at `CapabilityRequirement.settings.connections` with parent interface
`{id: batten.network.egress, version: '1'}`. A connection is
`{id, host, methods, auth, limits}`, or the public-fetch connection
`{id, public, methods, limits}` described under [Public fetch](#public-fetch):

- `host` is one exact DNS name. No wildcards, no IP literals, no port other than 443.
- `methods` is a non-empty subset of `GET`, `POST`, `PUT`, `PATCH`, `DELETE`.
- `auth` is absent, a person's token (below) or a secret reference from `batten.secrets/1`. The host adds the
  credential as `Authorization: Bearer <value>`; the application never sees it. A connection with `auth` requires the
  secrets capability and admission refuses it otherwise. `auth: {person: {audience}}` sends the
  signed-in person's own token for that audience instead, under the rules in CONTRACT-017. The
  operator approves each pair of audience and host (`Caps.person_hosts`, or
  `egress/person/<audience>@<host>` in the ledger), and `EgressBinding.person` supplies the token.
  Only the Databricks host has a source for it.
- `limits` may lower, never raise, the host's timeout and response-size caps.

### Rules the host enforces

1. Scheme is `https`. Anything else is refused.
2. The request host equals the connection's `host`. A redirect to any other host is
   refused, not followed. The public-fetch connection is the only exception (below).
3. Only declared methods are sent.
4. Timeouts and response size are capped by the host binding.
5. The host may refuse a declared host at the binding (operator approval). A refused
   connection is `capability_unavailable` at admission.

### Public fetch

This amends the one-approved-host rule for one declared connection per application, the
public-fetch connection, so an application can fetch pages from hosts nobody can list in advance
(source capture, for example). It is the only connection that names no host.

Declaration: `{id, public: {per_minute}, methods: ["GET"], limits}`. A connection has either
`host` or `public`, never both, and at most one connection in a declaration is public.
`methods` must be exactly `["GET"]`. `auth` is refused: no secret and no person's token ever
goes to a host the application chooses. `per_minute` is an integer from 1 to 600.

What the host keeps:

1. **Approval.** The connection is unreachable until the operator approves it. Without a
   ledger that is `Caps.public_fetch`, a map from connection id to the most fetches a minute
   allowed (the local profile's `egress.public_fetch`). With a ledger it is the grant
   `egress/public/<id>`, required, risk `external`, whose params show the approver
   `hosts: "any public host"`, `port: 443`, `methods: ["GET"]`, what it `sends`, `per_minute`
   and any lower limits. The approver may lower `per_minute` as a condition to another
   positive integer, never raise it; zero, a negative number or a fraction is refused at the
   decision. The ledger is asked again before every fetch, so revoking stops the next one. The
   approved rate is read when the host starts: a grant revoked and approved again at a lower
   rate takes effect at the next start, as `methods` on an approved host does. On a
   ledger-bound host the grant is the only approval: `Caps.public_fetch` from the binding is
   replaced.
2. **An outbound data channel, stated.** The URL's host, path and query, and the values of
   the allowed headers, are the application's choice, so anything the application can read, a secret it may resolve
   (`secrets/use/<purpose>`) included, can leave in them to any public host. The pairing of
   secrets with hosts does not confine a revealed secret once this connection is approved.
   The approver's params say so (`sends`). Request headers are limited to `Accept`,
   `Accept-Language`, `User-Agent`, `If-None-Match`, `If-Modified-Since` and `Range`; any
   other header, `traceparent` included, and a header value over 256 characters, is
   `invalid_request`. The audit records the host only, so what left in a path, a query or a
   header cannot be reconstructed from it. Response timing is not hidden: a resolver may
   answer a missing name and a private one at different speeds, so the single refusal code
   (rule 5) does not stop a caller that measures time from telling them apart.
3. **The address rule.** Every fetch resolves the URL's name and applies the public-address
   policy above before connecting, and TLS verifies the certificate against that name.
   Admission refuses the connection (`capability_unavailable`) unless the transport offers
   `isolated()` (one that raises counts as absent), a transport for public fetches whose
   `address_policy` has a `check` that refuses every kind of
   private answer (tried with one address of each kind it must refuse). `HttpsTransport`
   returns one with the public-address policy whatever its own setting, so a local
   `allow_private_hosts` never applies to public fetches.
4. **Own pools.** Public fetches run on that isolated transport's own send and lookup
   threads (`HttpsTransport(public_concurrent=4)`). A hostile name server or a slow host
   chosen by a URL holds only those, and never delays a connection to an approved host.
5. **One answer for unreachable.** A name that resolves to a non-public address and a name
   that does not resolve, or any other failure to reach the host, are both `egress_failed`
   to the application, so it cannot map internal names. The audit frame keeps the real code
   (`egress_refused` or `egress_failed`).
6. **The URL rule.** `Connection.fetch(url, *, headers)` takes one absolute URL of at most
   8192 characters: scheme `https`, a DNS name that matches the host pattern (no address
   literals, no user information, no trailing dot, and a last label of letters, so a
   punycode top-level domain is refused), no port other than 443, no fragment, and a path and
   query of printable ASCII. Anything else is `invalid_request` before any lookup. `request()`
   on this connection, and `fetch()` on any other, are `invalid_request`.
7. **A rate limit.** At most the lower of the declared and the approved `per_minute` fetches
   in any 60 seconds; the next is `rate_limited` and is not sent. The count lives in the host
   binding (`EgressBinding.rates`), so it spans invocations in one process; replicas count
   apart. A refused URL or header does not count.
8. **Redirects.** A redirect is returned to the application, not followed and not refused
   (two `Location` headers are still refused, as `egress_failed`). Fetching its `Location` is another
   fetch, under every rule here.
9. **No credential, no trace.** The host adds no `Authorization` and no `traceparent`, and
   the header list above keeps the application from adding them. A compressed body is
   returned and counted as sent; the host never inflates it.
10. **Per-fetch audit.** Every fetch, refusals included, is captured with the host it went
    to (below).

The workspace's network policy must allow it as well. On Databricks the serverless network
policy is a separate allowlist the workspace operator sets; with a restricted policy only the
domains listed there are reachable, and the rest fail as `egress_failed`. Batten cannot read
or change that policy. Scheduling the fetch in a worker or job, and which operation may call
it, is the application's declaration; this contract only bounds the connection.

### Client

`batten.network.egress.connection(context, id)` returns a `Connection` without I/O.
`Connection.request(method, path, *, query, json, headers)` returns a `Response` with
status, headers and bounded body. The application supplies the path, not the host.
The `Authorization` and `Cookie` headers cannot be set by the application. The host adds
`traceparent` (CONTRACT-001) unless the application sets it.

### Audit

Each call is captured as connection ID, method, status and duration. URLs with query
strings, headers and bodies are not captured. A public fetch is captured with its host as
well (`Authority.observe(..., host=)`, written as `GET 200 host=<name>`; `host=-` when the
fetch was refused before its URL was read). Its path and query are not captured.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Connection not declared | `unknown_connection` | No |
| Method not declared | `method_not_allowed` | No |
| Scope closed or expired | `permission_denied` | No |
| Person's token asked for, and nobody is signed in or there is none for the audience | `permission_denied` | No |
| Redirect off host (not on the public-fetch connection) | `egress_refused` | No |
| Public fetch to a name that is non-public, missing or unreachable | `egress_failed` (audit keeps `egress_refused` or `egress_failed`) | Caller decides |
| Public fetch URL not `https` on a DNS name at port 443, a header not on its list, or `request()` on it | `invalid_request` | No |
| Public-fetch connection not approved, or a transport without the public-address rule | `capability_unavailable` | No |
| More public fetches than `per_minute` in 60 seconds | `rate_limited` | After the window |
| Name resolves to a non-public address | `egress_refused` | No |
| Total time over `timeout_ms`, or size cap | `egress_limit` | Caller decides |
| Remote or transport failure | `egress_failed` | Caller decides |

## Open Questions

1. Whether `umf.connect` lives here, beside CONTRACT-009, or stays a UMF extension
   package with the studio. This contract works with either.
2. Whether a deployed host should ever allow private-network targets (today only a local operator can, with `allow_private_hosts`).
3. Whether the public-fetch rate should be shared across replicas (a database-backed counter)
   rather than per process.
