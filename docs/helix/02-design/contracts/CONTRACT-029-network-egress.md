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
      version: "0.1.0"
      title: Batten network egress connection
      path: docs/helix/02-design/schemas/network-egress.schema.json
      schemaFormat: json-schema
---

# CONTRACT-029: Network egress

**Contract ID**: CONTRACT-029
**Type**: host capability, built in `batten.network.egress` and wired by `HostCapabilities`
**Version**: 0.1.0; capability `batten.network.egress/1`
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
site-specific NAT64 translation prefixes require deployment network controls. One bad answer
refuses the name. The socket goes to the checked address and TLS still verifies the certificate against
the approved name, so a changed DNS answer between check and connect cannot be used. The
refusal carries no address. The rule is on by default on every host. A local operator may set
`allow_private_hosts` in the profile, which lets private, loopback and link-local answers
through (never the metadata addresses, unspecified, multicast or reserved ones); a deployed
Databricks host has no such setting. One deadline (`timeout_ms`) covers name resolution, connect, handshake,
request, headers and body; passing it is `egress_limit`. For a connection that carries a person's
token it also covers recording the call and getting that token, and when no time is left nothing is
sent. A malformed or truncated reply is
`egress_failed`. Egress uses its own bounded thread pools. A deployed host refuses to start with an
egress transport that does not report the public-address policy.

On Databricks the host passes the same transport. Approved hosts and secret pairing come only
from ledger grants. The workspace's serverless network policy is a second, independent allowlist
that Batten cannot read or change: a host approved in the ledger but blocked there fails as
`egress_failed`. Whether a deployed app reaches the public internet through an address the rule
accepts has not been run on a workspace.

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
`{id, host, methods, auth, limits}`:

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
   refused, not followed.
3. Only declared methods are sent.
4. Timeouts and response size are capped by the host binding.
5. The host may refuse a declared host at the binding (operator approval). A refused
   connection is `capability_unavailable` at admission.

### Client

`batten.network.egress.connection(context, id)` returns a `Connection` without I/O.
`Connection.request(method, path, *, query, json, headers)` returns a `Response` with
status, headers and bounded body. The application supplies the path, not the host.
The `Authorization` and `Cookie` headers cannot be set by the application. The host adds
`traceparent` (CONTRACT-001) unless the application sets it.

### Audit

Each call is captured as connection ID, method, status and duration. URLs with query
strings, headers and bodies are not captured.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Connection not declared | `unknown_connection` | No |
| Method not declared | `method_not_allowed` | No |
| Scope closed or expired | `permission_denied` | No |
| Person's token asked for, and nobody is signed in or there is none for the audience | `permission_denied` | No |
| Redirect off host | `egress_refused` | No |
| Name resolves to a non-public address | `egress_refused` | No |
| Total time over `timeout_ms`, or size cap | `egress_limit` | Caller decides |
| Remote or transport failure | `egress_failed` | Caller decides |

## Open Questions

1. Whether `umf.connect` lives here, beside CONTRACT-009, or stays a UMF extension
   package with the studio. This contract works with either.
2. Whether a deployed host should ever allow private-network targets (today only a local operator can, with `allow_private_hosts`).
