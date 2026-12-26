---
ddx:
  id: CONTRACT-028
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-006
      kind: informed_by
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
  schemas:
    - id: batten.secrets.values
      version: "0.1.0"
      title: Batten secret reference
      path: docs/helix/02-design/schemas/secrets.schema.json
      schemaFormat: json-schema
---

# CONTRACT-028: Secrets

**Contract ID**: CONTRACT-028
**Type**: host capability, built in `batten.secrets` and wired by `HostCapabilities`
**Version**: 0.1.0; capability `batten.secrets/1`
**Related**: PRD FR-25; ADR-006; CONTRACT-003/004

## Status

Built in `batten.secrets`; see [the guide](../../guide/developer/secrets-and-egress.md). A declared
purpose is a request. With a permission ledger bound (CONTRACT-027) the use is `secrets/use/<purpose>`
and sending it to a host is `secrets/send/<purpose>@<host>`, both credential-class permissions with two
approvers, and both are checked on each call. Values are never audited.

## Purpose

Let an application use a credential the host holds without the application, its
definition, its audit trail or its diagnostics ever containing the value. This is
PRD FR-25 as a capability an application can require.

## Scope and Boundaries

An application names a **purpose**, such as `crm-api`. The host profile binds each
purpose to a source. The application never names a file, a scope or a vault.
Version 1 covers resolving one value for one call. Rotation, creation, listing and
writing secrets are outside version 1.

Sources are a host choice. Local hosts read a typed file layer (ADR-006); a
Databricks host reads a secret scope. Both satisfy the same interface.

## Normative Surface

`schemas/secrets.schema.json` owns the serialized reference and requirement shapes.

### Declaration

Place a list at `CapabilityRequirement.settings.secrets` with parent interface
`{id: batten.secrets, version: '1'}`. Each item is `{purpose, description, required}`.
`purpose` is a lowercase slug unique within the application. `required` defaults to
true; admission refuses a missing required purpose with `capability_unavailable`.

A secret reference elsewhere in an application, for example in a connection declared
under `batten.network.egress/1`, is `{"secret": {"purpose": "<slug>"}}`. It MUST
name a declared purpose. It never carries a value.

### Binding

The host profile binds each declared purpose under `binding.settings.secrets` to a
source of kind `file` or `databricks-scope`, with the key to read. Binding values are
operator configuration and are never returned to the application.

A Python Worker can supply a `SecretSource` over its `WorkerEntrypoint.env` through
the same `SecretsBinding` composition API. The operator maps purposes to the
names of text secret bindings configured on the Worker. The source accepts
names starting with an ASCII letter and containing ASCII letters, digits, or
underscores. Missing and non-text bindings are unavailable. The Worker receives
text variables and secrets through the same object, so the operator owns the
selection of secret bindings.

### Client

`batten.secrets.resolve(context, purpose)` returns a `Secret` for the invocation in
`context`. A `Secret` exposes `reveal() -> str` and nothing else. Its `repr`, `str`,
JSON encoding and pickling produce a fixed redaction marker. The value is not cached
past the invocation. An undeclared purpose is refused as `unknown_secret_purpose`
without consulting any source.

### Audit and diagnostics

Each resolution is captured as purpose, invocation, actor and outcome. The value, the
source key and the source location are never captured. A failed resolution reports the
purpose only.

A host provider's read of an operator credential, for a notification channel or the ontology
gateway, is recorded like a resolution, as `secret:<purpose>:host:notify:<channel>` or
`secret:<purpose>:host:ontology`. What permits it is the capability's own permission, such as
`notify/channel/<id>`; a decision on `secrets/use/<purpose>` governs an application resolving
the value itself.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Purpose not declared | `unknown_secret_purpose` | No |
| Declared, bound source missing it | `secret_unavailable` | After operator action |
| Source unreachable | `secret_unavailable` | Yes |
| Actor not permitted to use it | `permission_denied` | No |

## Open Questions

1. Whether tablespec's `password_secret_ref` adopts this reference shape, or keeps its
   own and is mapped at the boundary.
2. Whether `file` sources need a permission check beyond the file layer rules of ADR-006.
