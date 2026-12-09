---
ddx:
  id: CONTRACT-014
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

# CONTRACT-014: Batten deployment vocabularies registered with UMF

**Contract ID**: CONTRACT-014
**Type**: vocabulary boundary
**Version**: proposed 0.1.0
**Related**: CONTRACT-003/004/009/010

## Purpose

Use UMF as the interchange format between portable application authoring and
Batten deployment. A deployment tool uses separately versioned UMF documents
for composition, host selection and environment policy.

## Scope and Boundaries

UMF owns the envelope, native modeling language and extension registry. A
portable application declaration models business records, fields, keys and
relationships in UMF modules and can use versioned vocabularies for actions,
rules or UI. UX Builder Studio can author that declaration and its assets
independently of Batten.

Batten owns the three deployment vocabularies, their semantic admission and
provider bindings. Each is a versioned extension package whose JSON Schema
validates a payload under `extensions`. The payload's properties do not
become UMF model elements. A deployment tool registers the packages and
authors the separate deployment documents. The same tool may be presented
inside Studio as a publishing feature.

The deployment tool selects the SDK series in `batten.application`.
Declarative application authoring requires only the portable document's
vocabulary versions. When Studio authors a procedural code extension, that
workflow targets an exact Batten SDK and dependency closure under CONTRACT-003.

`batten.application` and `batten.host` carry the existing `application` and
`host` payloads of [composition.schema.json](../schemas/composition.schema.json)
unchanged; that schema stays authoritative and the packages are projections of
it. `batten.environment` is new. `batten.module` and `batten.ui`, also proposed
in CONTRACT-004, are not part of this contract.

This contract authorizes no runtime, provider or deployment implementation by
itself. One consumer exists: the Databricks Apps host of
[CONTRACT-015](CONTRACT-015-local-app-bundle.md) (module `batten.databricks.apps`
0.1.0) reads one document of each vocabulary at startup and admits only a
narrow profile of them: exactly that vocabulary at 0.1.0, no document modules,
the payload's kind and id matching the document, the relational `app-data`
requirement first, then only the requirements that host can bind: `jobs` and `schedules`
(`JOBS_REQUIREMENTS`), whose `settings` the host takes directly, and the
capability requirements (`CAPABILITY_REQUIREMENTS`), each named by its setting key
with its value under `settings.<key>`, explicit
users and no managers in `access` (see
`packages/batten-local/src/batten/hosting/databricks/_deployment.py`). The
packages declare `validation: structural`; semantic validators, and any other
provider, are separate qualification obligations.

## Normative Surface

| Package | Scope | Payload | Owns |
| --- | --- | --- | --- |
| [batten.application](../schemas/batten.application.package.json) 0.1.0 | document | `application` (CONTRACT-003) | An application's identity, SDK series, required capability interfaces with optional settings, artifacts, hooks and UI artifact |
| [batten.host](../schemas/batten.host.package.json) 0.1.0 | document | `host` (CONTRACT-004) | A host profile: mode, selected modules, and one provider binding per requirement |
| [batten.environment](../schemas/batten.environment.package.json) 0.1.0 | document | `environment` | Where one application is published for real use, and that environment's policy |

### Application requirements

A requirement is `{id, interface: {id, version}, required, provider?, settings?}`.
`interface.id` names a capability in Batten's service inventory
([services.json](../../../services.json), with its major version), and
`settings`, when present, follow that capability's settings schema. A missing
required capability refuses admission with `capability_unavailable`; an optional
one stays inactive. An application document is the same in every environment.
The composition descriptor's artifact inventory pins the portable app by
document ID and the SHA-256 of its original bytes. It can also pin prepared
execution and UI artifacts. The portable app does not reference the descriptor.

### Environments

An environment binds one composition descriptor, one portable app release
and one host profile. Each executable environment MUST supply all three pins
and match the release to an artifact in the pinned descriptor's inventory.
The descriptor and host pins cover document IDs, versions and original byte
digests. The environment carries:

| Member | Meaning |
| --- | --- |
| `application`, `release` | Exact Batten composition descriptor and exact portable app document |
| `host`, `bindings` | Exact host profile and consumer-scoped refinements of its bindings |
| `access.use`, `access.manage` | Principals who may open the application, and who may change or redeploy it |
| `publish` | Principals who may publish a release here, approvers, and whether approval is required before a plan is applied |
| `roles` | For each role the application declares, the principals who hold it here |
| `secrets` | Opaque secret references by purpose, resolved per call by the host's secret provider; never values |
| `data` | The data resource and its migration policy; `preserve` keeps every row, and a release that cannot refuses publication |

Principals are `user:<email>`, `group:<name>`, `service-principal:<id>` or
`everyone`, compared exactly. Group names are the environment's own;
display names never resolve. The host resolves these selectors against its
trusted identity binding and evaluates current authority. Role IDs MUST
resolve through the app's declared role vocabulary at the pinned release.
Missing role semantics refuse nonempty mappings. The environment assigns
principals to declared roles.

## Precedence and Compatibility

Packages are pinned exactly (0.1.0 against UMF core 0.10.0). Unknown members are
preserved; unknown relevant meaning blocks eligibility even when structure is
valid. composition.schema.json wins over a package projection that disagrees;
the projection is then corrected. Bindings use the CONTRACT-004 key of exact
consumer ArtifactRef plus requirement ID. The consumer is the original
composition descriptor named by `application`. For that same pair, an
environment binding overrides the host profile binding. Admission MUST refuse
duplicate keys within either input and environment bindings for a mismatched
consumer or undeclared requirement. Host bindings for other consumers remain
independent. All selected bindings still undergo normal provider and cohort
assessment.

## Error Semantics

| Condition | Code | Effect |
| --- | --- | --- |
| A package's structure does not hold | UMF `EXTENSION_STRUCTURE` | The document is invalid |
| A pinned document or release fails to resolve to its exact supplied identity and bytes, or the release is outside the composition inventory | `artifact_invalid` | Publication refuses |
| An environment binding names a different consumer or undeclared requirement, or two bindings in the same input share a key | `environment_binding_invalid` | Publication refuses |
| A required application requirement has no binding in the environment or its host | `capability_unavailable` | Publication refuses |
| A role mapping cannot be resolved against the pinned application vocabulary | `environment_role_unknown` | Publication refuses |
| A secret entry carries a value where a reference belongs | `secret_literal_refused` | Publication refuses; nothing is stored |
| Publication without a required approval | `approval_required` | The plan waits; nothing is applied |

## Examples

The fabricated example separates the [portable timesheet model](../schemas/timesheets.example.umf.json)
from its [composition descriptor](../schemas/application.example.umf.json),
[host profile](../schemas/host.example.umf.json) and
[environment](../schemas/environments.examples.umf.json).
The environment pins the other three files by original byte digest. The
host and environment bindings reference the same exact composition descriptor.
The example uses an empty role mapping because the model declares no role
vocabulary. The Lakebase and job bindings illustrate configuration shape.

## Schema Basis

Packages follow UMF core 0.10.0's `spec/core/extension-package.schema.json`;
each package validates against it. The `application`, `host`, `binding`,
`requirement`, `pin`, `artifact`, `hook` and `target` definitions are copied
from composition.schema.json without change.
