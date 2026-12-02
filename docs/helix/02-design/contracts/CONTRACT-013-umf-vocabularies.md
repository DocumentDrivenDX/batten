---
ddx:
  id: CONTRACT-013
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-009
      kind: informed_by
    - id: CONTRACT-010
      kind: informed_by
  schemas:
    - id: batten.application
      version: "0.1.0"
      title: Batten application vocabulary
      path: docs/helix/02-design/schemas/batten.application.package.json
      schemaFormat: umf-extension-package
    - id: batten.host
      version: "0.1.0"
      title: Batten host profile vocabulary
      path: docs/helix/02-design/schemas/batten.host.package.json
      schemaFormat: umf-extension-package
    - id: batten.environment
      version: "0.1.0"
      title: Batten environment vocabulary
      path: docs/helix/02-design/schemas/batten.environment.package.json
      schemaFormat: umf-extension-package
---

# CONTRACT-013: Batten vocabularies registered with UMF

**Contract ID**: CONTRACT-013
**Type**: vocabulary boundary
**Version**: proposed 0.1.0
**Related**: CONTRACT-003/004/009/010

## Purpose

Carry an application's requirements, a host profile and an environment as UMF
documents, validated through UMF's public extension registry, so every tool
that builds, hosts or deploys Batten applications reads and writes one format
that UMF owns, instead of tool-specific configuration.

## Scope and Boundaries

UMF owns the document envelope, extension registration and structural
validation. Batten owns the meaning of these three vocabularies, their semantic
admission, and the providers that act on them. Tools that author applications
(for example an application builder) produce and consume these documents and
register the packages; they define no parallel configuration format.

`batten.application` and `batten.host` carry the existing `application` and
`host` payloads of [composition.schema.json](../schemas/composition.schema.json)
unchanged; that schema stays authoritative and the packages are projections of
it. `batten.environment` is new. `batten.module` and `batten.ui`, also proposed
in CONTRACT-004, are not part of this contract.

No runtime, provider, admission or deployment implementation is authorized by
this contract. The packages declare `validation: structural`; semantic
validators are a separate qualification obligation.

## Normative Surface

| Package | Scope | Payload | Owns |
| --- | --- | --- | --- |
| [batten.application](../schemas/batten.application.package.json) 0.1.0 | document | `application` (CONTRACT-003) | An application's identity, SDK series, required capability interfaces with optional settings, artifacts, hooks and UI artifact |
| [batten.host](../schemas/batten.host.package.json) 0.1.0 | document | `host` (CONTRACT-004) | A host profile: mode, selected modules, and one provider binding per requirement |
| [batten.environment](../schemas/batten.environment.package.json) 0.1.0 | document | `environment` | Where one application is published for real use, and that environment's policy |

### Application requirements

A requirement is `{id, interface: {id, version}, required, provider?, settings?}`.
`settings`, when present, follow the named interface's own contract. A missing
required capability refuses admission with `capability_unavailable`; an optional
one stays inactive. An application document is the same in every environment.

### Environments

An environment binds exactly one application release to exactly one host
profile for real use, and carries everything environment-specific:

| Member | Meaning |
| --- | --- |
| `application`, `release` | The application's document id and exact version, and the deployed document's artifact id and SHA-256 |
| `host`, `bindings` | The host profile, and bindings for this application's requirements that refine the profile's (the same requirement id: the environment's applies) |
| `access.use`, `access.manage` | Principals who may open the application, and who may change or redeploy it |
| `publish` | Principals who may publish a release here, approvers, and whether approval is required before a plan is applied |
| `roles` | For each role the application declares, the principals who hold it here |
| `secrets` | Opaque secret references by purpose, resolved per call by the host's secret provider; never values |
| `data` | The data resource and its migration policy; `preserve` keeps every row, and a release that cannot refuses publication |

Principals are `user:<email>`, `group:<name>`, `service-principal:<id>` or
`everyone`, compared exactly. Group names are the environment's own;
display names never resolve.

## Precedence and Compatibility

Packages are pinned exactly (0.1.0 against UMF core 0.10.0). Unknown members are
preserved; unknown relevant meaning blocks eligibility even when structure is
valid. composition.schema.json wins over a package projection that disagrees;
the projection is then corrected. An environment's binding wins over the host
profile's for the same requirement; nothing else in a host profile is
overridden.

## Error Semantics

| Condition | Code | Effect |
| --- | --- | --- |
| A package's structure does not hold | UMF `EXTENSION_STRUCTURE` | The document is invalid |
| A required application requirement has no binding in the environment or its host | `capability_unavailable` | Publication refuses |
| An environment role names a role the application does not declare | `environment_role_unknown` | Publication refuses |
| A secret entry carries a value where a reference belongs | `secret_literal_refused` | Publication refuses; nothing is stored |
| Publication without a required approval | `approval_required` | The plan waits; nothing is applied |

## Examples

[environments.examples.umf.json](../schemas/environments.examples.umf.json) is
one UMF document carrying all three payloads for a fabricated application: two
requirements, a host profile with a Lakebase binding, and an environment with a
job binding, access, approval, three role mappings, a secret reference and its
data resource. Registered through UMF's public `Registry.register` with the
UMF 0.10.x Node SDK, the document validates (structure checked; semantics
reported unchecked), and an environment whose `access.use` holds a display name
instead of a principal is refused with `EXTENSION_STRUCTURE`.

## Schema Basis

Packages follow UMF core 0.10.0's `spec/core/extension-package.schema.json`;
each package validates against it. The `application`, `host`, `binding`,
`requirement`, `pin`, `artifact`, `hook` and `target` definitions are copied
from composition.schema.json without change.
