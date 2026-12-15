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

Read from UMF 0.10.19, the version Batten pins, and tried against the studio's fabricated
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
  document})`, and the provider would register it as the semantics of `umf.actions`, as
  `registerActions` does. Tried: a write frame that names a missing record gives
  `ACTION_REFERENCE`, as it does in JavaScript. The package itself ships in the wheel
  (`umf/action_runtime_resources/actionsPackage.json`), and so do `umf.tables`,
  `umf.binding` and the saga package. `umf.ddd` and `umf.dashboard`, which the JavaScript
  `createUmfRegistry` carries, do not.
- **Limits exist.** `max_work` stops a run with `RESOURCE_LIMIT`, and `deadline_ms` (with a
  `now` clock) stops it with `DEADLINE`.
- **Cost.** On a developer laptop, building the registry and the action engine took about
  2.3 s once, and each validation of the 561 KB example about 1 s. The process grew to
  about 140 MB. That was one run, not a benchmark.

## 4. Where validation runs

On the host. Validation is a capability on the hook's context, `umf`, served by a provider
that holds UMF core and the admitted packages. A Python hook calls it in-process. A
TypeScript hook calls it through the capability table (SD-007 §5), so the document crosses
the protocol as JSON and the answer comes back the same way.

Alternatives, and why not:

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

## 5. JavaScript semantics

The host checks structure for the app's own packages and runs full UMF meaning for the
packages it bundles (`umf.actions` first). It does not run the app's semantics. It
tells the caller where UMF would have called them, and the caller runs them on the same
document.

How the host finds those places: it registers each of the app's packages with a
placeholder callback. UMF calls the placeholder exactly where it would call the real
semantics: once per occurrence of the extension, after that occurrence's structure has
passed. The placeholder records `{vocabulary, version, path, scope}` and returns nothing.
Tried on the studio's example: the placeholders recorded `/extensions/umf.app` and
`/extensions/umf.ux` at document scope, and UMF reported no `SEMANTICS_UNCHECKED` for
them. The host then answers as UMF would without semantics: a `SEMANTICS_UNCHECKED`
warning at each recorded path, and `complete: false`. It adds the recorded list as `deferred`, and
`complete_when_deferred_run`, which is UMF's own `complete` with the placeholders in
place. A caller that ignores `deferred` sees UMF's conservative answer.

A caller that passes semantics gets a merged answer. The rules are the same in Python and
in the TypeScript runner, and shared test vectors check both:

1. For each `deferred` entry with a function for its vocabulary, read the value at
   `path` in the document that was sent, and call the function with that value and
   `{document, path, scope}`.
2. Each result is a list of `{code, path, message, severity}`, with severity `error` or
   `warning`. Anything else fails the call in the hook with `semantics_malformed`. An
   exception from the function reaches the hook unchanged; it is the hook's own code.
3. Drop the `SEMANTICS_UNCHECKED` warning at each handled path, and add the function's
   diagnostics.
4. `valid` is true when the host's `valid` is true and no function added an error.
   `complete` is true when `complete_when_deferred_run` is true and every deferred entry
   was handled.
5. Entries without a function stay in `deferred`, with their warnings.

In the TypeScript runner the merge happens in the hook's process, so functions never cross
the protocol. Their time counts against the hook's own deadline.

What the studio would still do in its hook:

- check its app profile (`checkProfile`: core version, the closed set of vocabularies);
- call `context.umf().validate(doc, {semantics: {"umf.app": appSemantics, "umf.ux":
  uxSemantics, "umf.connect": connectSemantics}})`. One call replaces both of today's
  passes: core and the studio's packages, then `umf.actions` on a reduced document. The
  host validates `umf.actions` in the same run, so the studio stops filtering
  `UNKNOWN_EXTENSION` for it;
- turn the result into its verdict (`verdict`, which accepts `ACTION_UNCHECKED`) and
  refuse the save, or `proceed` with the new version;
- validate its Batten deployment documents with
  `validate(doc, {vocabularies: ["batten.application", "batten.host",
  "batten.environment"]})`, if the host offers Batten's own packages (§6, open question 6).

Compiling an app's table deployment (`compileTableDeployment`) is not part of this design.
It is the studio's separate gap for each app's draft data.

## 6. What it validates against

Three sources, fixed when the host starts:

| Source | Packages | Semantics | Admitted by |
| --- | --- | --- | --- |
| UMF core | The core schema of the installed `umf-core` | UMF's | Batten's pin (`umf-core==0.10.19` today) |
| Bundled | Packages the host offers by id and version: `umf.actions` 0.1.0 first. Batten's own `batten.application`, `batten.host` and `batten.environment` 0.1.0 (CONTRACT-014) are a candidate | UMF's (actions), structural (Batten's) | The release names them; the host refuses one it doesn't offer |
| Release | JSON extension packages the app carries, such as the studio's `umf.app`, `umf.ux`, `umf.connect` | Deferred to the caller (§5) | The operator, by digest |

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
result = await umf.validate(document, vocabularies=None, semantics=None)
```

`semantics` maps a vocabulary id to a callable `(value, context) -> list[Diagnostic]`.
Python callables could be registered with UMF directly. The provider still runs them by
the merge in §5, so Python and TypeScript hooks get the same answer.

**TypeScript** (capability table, §8):

```ts
const result = await context.umf().validate(document, { vocabularies, semantics });
// or, for a document stored earlier in the call:
const result = await context.umf().validate({ stored: { resource, key } }, { semantics });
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
| `complete` | UMF's `complete`. False while anything is deferred |
| `complete_when_deferred_run` | `complete` if every deferred entry's semantics run and add nothing incomplete |
| `diagnostics` | `[{code, path, message, severity}]`, UMF's order, then the host's `SEMANTICS_UNCHECKED` warnings |
| `deferred` | `[{vocabulary, version, path, scope}]`, the semantics left to the caller (§5) |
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
`complete`, counts of errors, warnings and deferred entries, the duration, and the refusal
code if any. Never the document or the diagnostic messages, which can carry the app's
content.

**Permissions.** No permission-ledger check is proposed. Validation has no effect and
reads only what the caller passes (or a stored object the storage capability has already
checked). Open question 2.

## 8. How it fits what Batten has

- **Portable surface.** `batten.umf` in `novirhyza-batten`, standard library only: the
  `UmfValidation` protocol, the result and diagnostic values, the settings parser and the
  merge of §5. The hook `Context` gains `umf()`. The import boundary already has a `umf`
  root that may import only `contracts`.
- **Provider.** A module that imports `umf-core`, in `novirhyza-batten-local` behind a new
  `umf` extra (`umf-core==0.10.19`, pinned with the other UMF packages), named in the way
  of `batten.umf_postgres`, for example `batten.umf_core`. ADR-003's `novirhyza-batten-umf`
  is the alternative (open question 1).
- **Capability table.** `("umf", "validate")` is a new entry. SD-007 versions the table
  with the protocol. The messages do not change, so this proposes table version 2 and
  protocol `batten.hook.node/1` unchanged (open question 3).
- **Admission validation later.** The same provider can serve the host's own check of a
  release (CONTRACT-003 ValidationEvidence), which was the first plan for `batten.umf`.
  This design does not build that.
- **Service inventory.** `umf-validation` is a `requested` capability with interface
  `batten.umf.validation/1` and this design as its record. It becomes `designed` when a
  contract declares the interface, and `shipped` with slice 1.

## 9. Slices

Each slice is small, ordered, and tested on fabricated documents and packages only.

1. **Python hooks on the local host.** `batten.umf` (protocol, values, merge) and the
   provider: core, operator-supplied packages, `umf.actions` with UMF's action validator,
   limits, audit, the bounded pool. A contract declares `batten.umf.validation/1`.
   Tests: a valid document; a broken structure (`EXTENSION_STRUCTURE`); an action naming a
   missing record (`ACTION_REFERENCE`); an undeclared vocabulary (`UNKNOWN_EXTENSION`); a
   deferred package with and without Python semantics; a package that conflicts with a
   bundled one, refused at start; `document_too_large`, `limit_exceeded` from a tiny work
   budget and a short deadline, `busy`, `no_scope`; an audit frame with no content; the
   event loop answers while a validation runs.
2. **TypeScript hooks.** The table entry, `context.umf().validate` in the runner with the
   merge in-process, and `stored` input. Tests: the slice 1 cases through `NodeHook`; a
   JavaScript semantics function whose error makes the result invalid; the shared merge
   vectors run in pytest and `bun test`; an inline document over the message bound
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

## 10. Open questions

1. **Where does the provider ship?** In `novirhyza-batten-local` behind a `umf` extra now,
   or as ADR-003's `novirhyza-batten-umf`?
2. **No ledger check.** Is a capability with no effect right to skip the permission
   ledger, gated only by the scope and the app's declaration?
3. **Table version.** Is a new entry with unchanged messages table version 2 under
   `batten.hook.node/1`, or should it wait for SD-007 slice 2's table?
4. **UMF parity in Python.** Batten would build `umf.actions` meaning from
   `umf.rust_codegen.CodegenEngine`, which the `umf` package does not export from its
   root. Should UMF add a Python `register_actions` (and ship `umf.ddd` and
   `umf.dashboard` in the wheel) first, so Batten calls one public function?
5. **UMF version skew.** The host's UMF (0.10.19) can differ from the author's (the
   studio's Node SDK is 0.10.10). Is reporting `umf.version` enough, or should a release
   pin the UMF version it was checked with, and the host refuse another?
6. **Batten's own packages.** Should the host offer `batten.application`, `batten.host`
   and `batten.environment` as bundled packages, structural as CONTRACT-014 says?
7. **Threads or processes.** If `umf-core`'s native validation holds Python's GIL, the
   pool must be processes, not threads. Slice 1 would measure it. Is a process pool
   acceptable on the local host?
