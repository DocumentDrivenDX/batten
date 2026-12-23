---
ddx:
  id: SD-011
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-014
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-040
      kind: informed_by
    - id: SD-007
      kind: informed_by
    - id: ADR-003
      kind: informed_by
    - id: ADR-008
      kind: informed_by
---

# SD-011: UMF validation a hook can call

**Status**: Proposed. Nothing in it is built. The service inventory lists it as a
`requested` capability (`umf-validation`), with this design as its record.

## 1. Why

A hook sometimes has to decide whether a UMF document is valid before it lets a change
through. The first consumer is UX Builder Studio. It is moving its own backend onto a
Batten host, and runs its records as a bundled app with TypeScript hooks (SD-007). Saving
a change to an app the studio builds must refuse an app that would be invalid. Today the
studio's Node server does that with UMF's SDK before it saves each new version. It
validates against UMF core, three extension packages of its own (`umf.app`, `umf.ux`,
`umf.connect`) and UMF's `umf.actions`.

A hook can't do that today:

- **UMF's Node SDK is a native module** (`umf_core_node.node`). A TypeScript hook runs with
  Node's permission model on, which denies native addons (SD-007 §3).
- **UMF's WebAssembly build is about 44 MB of wasm and 8 MB of JavaScript.** A hook is a
  fresh Node process per call, so it would load that on every call. It would also be a
  third-party dependency inside the hook, which CONTRACT-003 treats as a platform extension
  that needs owner approval and a pinned closure.
- **Batten's own UMF module is not built.** `batten.umf` is in the
  [architecture's module table](../architecture.md) and has a planned distribution
  (`novirhyza-batten-umf`, ADR-003). ADR-008 gives it UMF parsing and validation, and
  [ROADMAP.md](../../../../ROADMAP.md) lists it as not built. It was planned for the host
  checking an app it admits, not as something a hook can call.

The documents the studio validates are data: apps its users build and save as records.
They are never a release, so validating at admission would not see them.

## 2. What does not change

- A hook still reaches capabilities only through the context bound to its call's scope.
  The scope gate, audit frames and limits apply to this capability as to any other.
- No UMF code enters the hook process. A TypeScript hook gets no native module and no
  WebAssembly.
- Nothing in a release runs because the release says so. Extension packages are JSON, and
  the operator admits them by digest exactly as it admits hook modules (SD-007 §2,
  CONTRACT-015).
- UMF keeps the meaning of its documents. Batten calls UMF's public APIs and copies no
  validator.

## 3. What UMF offers today

Read from UMF 0.10.21, the version Batten pins, and tried against the studio's fabricated
timesheets example (a 561 KB app definition):

- **Python has the same registry API as JavaScript.** `umf-core` ships
  `umf.Registry.register_package(manifest, semantics=None)` and
  `umf.validate_document(value, registry, *, max_work, meter, is_cancelled, now,
  deadline_ms)`, which returns `Validation(valid, complete, diagnostics)`. Each diagnostic
  has `code`, `path`, `message` and `severity`. That is the shape the studio already uses.
  `umf-core` is already in Batten's dependency closure: `umf-access` and `umf-codegen` in
  the `authoring` extra depend on it.
- **A package's semantics are code, not data.** UMF's extension-package schema has no
  declarative rules: `semantics` is prose, and `capabilities.validation: "semantic"` says
  the consumer supplies a validator when it registers the package. The studio's packages
  are registered with JavaScript callbacks (`registerAppVocabularies` in
  `packages/app-definition/src/register.mjs`). They resolve references, parse the studio's
  expression language and check its UX rules across the whole document.
- **Without a callback, UMF checks structure only.** A package registered without
  semantics gets its JSON Schema checked. UMF then adds a `SEMANTICS_UNCHECKED` warning at
  that extension's path and reports `complete: false`. When a package's structure fails,
  UMF reports `EXTENSION_STRUCTURE` and skips its semantics, as the JavaScript SDK does.
- **A callback sees what the JavaScript one sees.** UMF calls it with the extension's value
  and a context holding `document`, `path` and `scope`.
- **`umf.actions` needs one more step in Python.** Registering the `umf.actions` package
  in Python checks its structure only. In JavaScript, `registerActions` adds UMF's Rust
  action validator as the package's semantics. Python can reach the same validator through
  `umf.rust_codegen.CodegenEngine.from_installed().call("inspectActions", {"source":
  document})`. That is not a public UMF name, so this design does not build on it: it asks UMF for
  a public `register_actions` in Python (section 10, question 4). Tried: a write frame that names a missing record gives
  `ACTION_REFERENCE`, as it does in JavaScript. The package itself ships in the wheel
  (`umf/action_runtime_resources/actionsPackage.json`), and so do `umf.tables`,
  `umf.binding` and the saga package. `umf.ddd` and `umf.dashboard`, which the JavaScript
  `createUmfRegistry` carries, do not.
- **Limits exist.** `max_work` stops a run with `RESOURCE_LIMIT`, and `deadline_ms` (with a
  `now` clock) stops it with `DEADLINE`. Both are raised as an error, not returned as a
  diagnostic, so a run that did not finish can't be mistaken for a verdict.
- **Cost.** On a developer laptop, building the registry and the action engine took about
  1.8 s once, and each validation of the 561 KB example about 1 s. The process grew to
  about 140 MB. That was four runs on one machine, not a benchmark.

## 4. Where validation runs

On the host. Validation is a capability on the hook's context, `umf`, served by a provider
that holds UMF core and the admitted packages. A Python hook calls it in-process. A
TypeScript hook calls it through the capability table (SD-007 §5), so the document crosses
the protocol as JSON and the answer comes back the same way.

Alternatives, and why not:

- **A pinned executable (CONTRACT-040).** The operator pins the application's own validator, and a
  hook runs it on the document. It needs no UMF interface in Batten, so it was tried: the studio's
  validator, bundled for Node with UMF's native module, run by `batten.pinned` on macOS under
  `sandbox-exec`. It gives the right answer on the 561 KB example, and takes about 13 s for each
  call against about 1 s here. About 5 s is validation, because the program validates twice, and
  most of the rest is Node loading UMF's SDK, which every call repeats. It also copies and hashes
  about 190 MB per call (Node, the native module and the script). A person waits for each save, so
  that is too slow. A program that stays running would fix it, and CONTRACT-040 leaves one out.
  Three more things would have to be built first: a host that serves the capability, its entry in
  the TypeScript hook table, and confinement on Linux. It stays the right answer for a validator
  that is not UMF's.

- **UMF's WebAssembly build in the hook.** About 52 MB to load in every hook process, a
  third-party dependency that needs owner approval under CONTRACT-003, and a second copy of
  UMF that can drift from the host's.
- **Validating in the bundled worker.** The worker is pure by contract: a snapshot in, a
  read result or row change out, no capabilities. SD-007 keeps it that way. It runs in
  Node too, so it has the same native-module problem.
- **Validating only at admission.** That is the original plan for `batten.umf` and it
  stays. It does not cover a document a hook makes while it runs, which is the studio's
  case.
- **A UMF service the hook calls through egress.** It works without Batten changes, and
  is roughly what the studio's Node server does now. It is one more service to deploy and
  credential, and Batten's limits and audit would not see what it does.
- **The host calling back into the hook for semantics mid-run.** UMF would call a host
  callback, and the host would ask the TypeScript process for each extension's result
  while UMF waits. This needs a new host-to-hook message and holds a validation thread
  while the hook runs. It is no more exact than §5, because UMF runs semantics only after
  structure passes and gives them only the document and a path.

## 5. The application's own semantics

The host checks the structure of the app's own packages, and runs full UMF meaning only for the
packages it bundles. It does not run the app's semantics, and it does not merge them. It returns
UMF's own answer unchanged: `complete: false`, with a `SEMANTICS_UNCHECKED` warning at each place
where a package's semantics did not run.

The hook holds the document, so it runs its own functions on it and decides. Nothing in Batten
repeats how UMF works out `valid` and `complete`, in either language. A hook that forgets its own
checks still sees `complete: false`.

An earlier version of this design had the host report the places as a `deferred` list, and Batten
merge the results in Python and in the TypeScript runner. The warnings already carry the places:
in the studio's example they are `/extensions/umf.app` and `/extensions/umf.ux`.

What the studio would still do in its hook:

- check its app profile (`checkProfile`: core version, the closed set of vocabularies);
- call `context.umf().validate(doc)`. The host validates core, the studio's packages and
  `umf.actions` in one run, where the studio makes two passes today;
- if it is valid, run the studio's own semantics for `umf.app`, `umf.ux` and `umf.connect` on the
  same document, as plain functions;
- turn the result into its verdict (`verdict`, which accepts `ACTION_UNCHECKED`) and
  refuse the save, or `proceed` with the new version;
- validate its Batten deployment documents with
  `validate(doc, {vocabularies: ["batten.application", "batten.host",
  "batten.environment"]})`, if the host offers Batten's own packages (§6, question 6).

Compiling an app's table deployment (`compileTableDeployment`) is not part of this design.
It is the studio's separate gap for each app's draft data.

## 6. What it validates against

Three sources, fixed when the host starts:

| Source | Packages | Semantics | Admitted by |
| --- | --- | --- | --- |
| UMF core | The core schema of the installed `umf-core` | UMF's | Batten's pin (`umf-core==0.10.21` today) |
| Bundled | Packages the host offers by id and version: `umf.actions` 0.1.0 first. Batten's own `batten.application`, `batten.host` and `batten.environment` 0.1.0 (CONTRACT-014) are a candidate | UMF's (actions), structural (Batten's) | The release names them; the host refuses one it doesn't offer |
| Release | JSON extension packages the app carries, such as the studio's `umf.app`, `umf.ux`, `umf.connect` | Left to the caller (§5) | The operator, by digest |

A release package is a member of the release, pinned by SHA-256 in the manifest like a
hook module. The operator admits it with the manifest digest at `--init` or `--readmit`.
On a host without bundles the operator passes each package as a path and a SHA-256, as
`node_hook` takes a module.

At start the host:

- registers every package with UMF, which refuses a malformed package;
- refuses a release package whose id is also bundled, so an app can't replace
  `umf.actions` with a weaker schema (`vocabulary_conflict`);
- refuses a duplicate id and version, a bundled id the host does not offer, and a member
  the manifest does not pin.

The host keeps one registry for each vocabulary set a call asks for, built on first use.

## 7. The interface

Interface `batten.umf.validation`, version 1, proposed. An app declares it in
`capabilities.json` under the key `umf_validation`:

```json
{
  "umf_validation": {
    "bundled": ["umf.actions@0.1.0"],
    "packages": [
      {"member": "vocabularies/umf.app@0.1.0.json"},
      {"member": "vocabularies/umf.ux@0.1.0.json"},
      {"member": "vocabularies/umf.connect@0.1.0.json"}
    ]
  }
}
```

Each package's id and version come from its own manifest, and the file name must match
them.

**Python.**

```python
umf = context.umf()
result = await umf.validate(document, vocabularies=None)
```

**TypeScript** (capability table, §8):

```ts
const result = await context.umf().validate(document, { vocabularies });
// or, for a document stored earlier in the call:
const result = await context.umf().validate({ stored: { resource, key } });
```

**Arguments** on the wire (`capability: "umf"`, `method: "validate"`):

| Field | Meaning |
| --- | --- |
| `document` | The UMF document as a JSON value. Bounded by the message size (1 MiB by default) |
| `stored` | Instead of `document`: `{resource, key}` of an object the hook can read through `storage`. The host reads it through the same capability, under the same scope, gate and audit |
| `vocabularies` | Optional. The ids to validate against, a subset of what the app declared. Default: all of them |

**Result:**

| Field | Meaning |
| --- | --- |
| `valid` | UMF's `valid` for what the host ran |
| `complete` | UMF's `complete`. False while a package's semantics have not run |
| `diagnostics` | `[{code, path, message, severity}]`, in UMF's order, `SEMANTICS_UNCHECKED` warnings included (§5) |
| `truncated` | True when diagnostics were cut to the limit. `valid` and `complete` still describe the whole run |
| `umf` | `{version}` of the host's `umf-core` |
| `vocabularies` | `[{id, version, sha256, source}]`, `source` being `core`, `bundled` or `release` |
| `document` | `{sha256, bytes}` of the document as the host validated it |

An invalid document is an answer, not an error.

**Refusals**, which a hook gets as a code (a Python hook as `UmfValidationError`):

| Code | When |
| --- | --- |
| `no_scope` | No live scope, as for every capability |
| `capability_unavailable` | The app did not declare `umf_validation`, or the host has no provider |
| `permission_denied` | The permission ledger refuses `umf/validate` |
| `document_too_large` | Over `max_document_bytes` |
| `invalid_input` | Neither or both of `document` and `stored`, or stored bytes that are not UTF-8 JSON |
| `vocabulary_unknown` | `vocabularies` names an id the app did not declare |
| `limit_exceeded` | UMF stopped on `RESOURCE_LIMIT` or `DEADLINE`. A run that did not finish is not a verdict, so the hook decides; the studio would refuse the save |
| `busy` | Every validation slot stayed taken until the call's deadline |
| storage codes | From reading `stored`, unchanged |

**Limits**, from the operator's host configuration, with proposed defaults:

| Limit | Default | Note |
| --- | --- | --- |
| `max_document_bytes` | 4 MiB | Stored documents. Inline ones are bound by the message size first |
| `max_validation_ms` | 10 s | Passed to UMF as `deadline_ms`, never past the scope's own deadline |
| `max_work` | from measurement | UMF's work budget, set in slice 1 from the fabricated fixtures |
| `max_diagnostics` | 1,000 | Each message cut to 2 KiB, so the reply fits the protocol's bound |
| `max_concurrent` | 2 per host | UMF runs off the event loop in a bounded pool |

**Audit.** One frame per call through the scope's capture, like other capabilities:
capability and method, the document's SHA-256 and size, the vocabulary pins, `valid`,
`complete`, counts of errors and warnings, the duration, and the refusal
code if any. Never the document or the diagnostic messages, which can carry the app's
content.

**Permissions.** Each call asks the permission ledger for `umf/validate`, risk class
`routine`, as other capabilities ask for their own keys (CONTRACT-027). An operator's policy may
approve that class automatically. Validation has no effect, but it spends
up to `max_validation_ms` of processor time and about 140 MB, so the operator may refuse it. The
application must also declare it.

## 8. How it fits what Batten has

- **Portable surface.** `batten.umf` in `novirhyza-batten`, standard library only: the
  `UmfValidation` protocol, the result and diagnostic values and the settings parser. The
  hook `Context` gains `umf()`. The import boundary already has a `umf` root that may import
  only `contracts`.
- **Provider.** The module that imports `umf-core`, in the distribution ADR-003 already names for
  it, `novirhyza-batten-umf`, pinned to the same version as the other UMF packages. A host without
  it refuses an application that declares the capability (`capability_unavailable`).
- **Capability table.** `("umf", "validate")` is a new entry. SD-007 versions the table
  with the protocol. The messages do not change, so this proposes table version 2 and
  protocol `batten.hook.node/1` unchanged (question 3).
- **Admission validation later.** The same provider can serve the host's own check of a
  release (CONTRACT-003 ValidationEvidence), which was the first plan for `batten.umf`.
  This design does not build that.
- **Service inventory.** `umf-validation` is a `requested` capability with interface
  `batten.umf.validation/1` and this design as its record. It becomes `designed` when a
  contract declares the interface, and `shipped` with slice 1.

## 9. Slices

Each slice is small, ordered, and tested on fabricated documents and packages only.

1. **Python hooks on the local host.** `batten.umf` (protocol and values) and the
   provider: core, operator-supplied packages, `umf.actions` with UMF's action validator once
   UMF makes it public, the ledger key, limits, audit, the bounded pool. A contract declares `batten.umf.validation/1`.
   Tests: a valid document; a broken structure (`EXTENSION_STRUCTURE`); an action naming a
   missing record (`ACTION_REFERENCE`); an undeclared vocabulary (`UNKNOWN_EXTENSION`); a
   package whose semantics did not run, reported as `complete: false`; a package that conflicts with a
   bundled one, refused at start; `document_too_large`, `limit_exceeded` from a tiny work
   budget and a short deadline, `busy`, `no_scope`; an audit frame with no content; the
   event loop answers while a validation runs.
2. **TypeScript hooks.** The table entry, `context.umf().validate` in the runner, and
   `stored` input. Tests: the slice 1 cases through `NodeHook`; an
   inline document over the message bound
   refused, and the same document validated by storage key.
3. **Bundled apps.** `vocabularies/<id>@<version>.json` members and the `umf_validation`
   settings in `capabilities.json`, admitted with the manifest digest. CONTRACT-015
   amended. Tests in the style of `tests/local/test_bundle_hooks.py`: admitted, refused
   when unpinned, refused on a file name that doesn't match its manifest, refused on an
   unknown bundled id, kept across `--readmit`.
4. **Databricks host**, after SD-007 slice 3 (hooks there). A probe that `umf-core`
   installs and validates in the Apps image, then admission of the setting.
5. **Later, if needed.** A result cache inside one app, keyed by document digest,
   vocabulary set and UMF version. Admission validation of a release with the same
   provider.

## 10. Questions for the owner, with a recommendation for each

1. **Does validation run on the host, or in a pinned executable?** Recommended: on the host, for
   the measured reason in section 4.
2. **Does Batten merge the application's own semantics into the answer?** Recommended: no
   (section 5). It can be added later without changing the result's meaning.
3. **Is a new entry with unchanged messages table version 2 under `batten.hook.node/1`, or should
   it wait for SD-007 slice 2's table?** Recommended: version 2 now, since no message changes.
4. **Should UMF add a Python `register_actions` first?** Recommended: ask for it now, and start
   slice 1 without `umf.actions`. A host that has only the package's structure to check says so,
   with `SEMANTICS_UNCHECKED`. If UMF has not shipped the function when the first consumer needs
   it, the owner decides whether to call `CodegenEngine` from one module until it does.
5. **The host's UMF can differ from the author's** (0.10.21 here, 0.10.10 in the studio's Node
   SDK). **Is reporting `umf.version` enough, or should a release pin it?** Recommended: report it.
   A pin would make every host upgrade refuse releases that still validate.
6. **Should the host offer `batten.application`, `batten.host` and `batten.environment` as bundled
   packages?** Recommended: not in slices 1 to 3. No hook needs them yet.
7. **If `umf-core`'s native validation holds Python's GIL, is a process pool acceptable on the
   local host?** Recommended: yes. Slice 1 measures it, and uses threads if they are enough.
8. **Which host is the first target?** Recommended: the local host, in slices 1 to 3. Hooks do not
   run on the Databricks host until SD-007 slice 3, so a deployed application cannot use this
   before then. A consumer with a deployed copy keeps its own check there until slice 4.
