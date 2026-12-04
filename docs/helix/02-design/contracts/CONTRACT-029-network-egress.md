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
- `auth` is absent or a secret reference from `batten.secrets/1`. The host adds the
  credential as `Authorization: Bearer <value>`; the application never sees it. A connection with `auth` requires the
  secrets capability and admission refuses it otherwise.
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
The `Authorization` and `Cookie` headers cannot be set by the application.

### Audit

Each call is captured as connection ID, method, status and duration. URLs with query
strings, headers and bodies are not captured.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Connection not declared | `unknown_connection` | No |
| Method not declared | `method_not_allowed` | No |
| Scope closed or expired | `permission_denied` | No |
| Redirect off host | `egress_refused` | No |
| Timeout or size cap | `egress_limit` | Caller decides |
| Remote or transport failure | `egress_failed` | Caller decides |

## Open Questions

1. Whether `umf.connect` lives here, beside CONTRACT-009, or stays a UMF extension
   package with the studio. This contract works with either.
2. Whether private-network targets are ever allowed, and under what binding.
