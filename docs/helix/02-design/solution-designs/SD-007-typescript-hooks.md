---
ddx:
  id: SD-007
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: ADR-009
      kind: informed_by
    - id: SD-002
      kind: informed_by
    - id: SD-003
      kind: informed_by
---

# SD-007: TypeScript hooks

**Status**: Slice 1 is built: `batten.nodehook` in `batten-local` (`node_hook`,
`NodeHook`, `NodeRun`, `PROTOCOL`), the runner, and protocol `batten.hook.node/1` with
capability table version 1 (egress, storage, jobs) on the local host. Not built: the
Databricks host (slice 3), the other capabilities in §5 and the `.d.ts` package (slice 2),
a process pool (slice 4). Only Node 22.22.0 on macOS has been run.

A bundled app (`batten run app.bab`) also admits hooks from its release (§2, "In the
release"): `hooks/<operation>.mjs` members pinned by the manifest, admitted with the
manifest digest at `--init`, beside a `capabilities.json` with the settings it declares
(CONTRACT-015). A hook may proceed with inputs it worked out (`proceed(inputs)`).

Where slice 1 settles or departs from the text below:

- **Network (§3).** On Node 22 the permission model denies file-system writes, reads
  outside the hook's directory, child processes, worker threads and `process.binding`, but
  not network access (`fetch` and `node:net` connect). Node 25 added `--allow-net`; not
  run. So on Node 22 the network trust is that of a Python hook.
- **Deadline (§3).** The process is killed when the host's timeout cancels the hook. The
  hook does not set its own timer from `deadline_monotonic`, because that value is in the
  host's clock, which a host may inject.
- **stderr (§4).** A hook has no handle on the audit capture, so the bounded stderr excerpt
  goes to an `observe` callback the operator passes (a `NodeRun` per call), or to the
  `batten.nodehook` logger. It is never in the outcome.
- **Storage (§5).** The methods keep the `ObjectStore` names: `write`, `read` (a bounded
  `open_read`), `stat`, `list`, `delete`. No multipart upload in version 1.
- **Jobs (§5).** A run crosses as `{job, run_id}`. A hook can address only runs `start`
  returned in the same call, as a Python hook holds only the `Run` objects it was given.
- **Failure rules (§4).** Once `proceed` has started (not only once it wrote), a failure
  is `uncertain`, with `proceed`'s invocation when it finished.
- Capability messages are answered one at a time, in the order they arrive.

## Why

CONTRACT-003 already allows application-local code in either language: *"Local
Python/TypeScript hooks and controls MAY add detailed behavior using language standard
facilities and the selected platform's public APIs."* ADR-009 and FEAT-002 (UI-10) say the
same, and the concerns list keeps "local Python/TypeScript hooks". Only the Python half is
built. `batten.capabilities` defines a hook as an async Python callable, and both hosts
take hooks as a mapping of Python callables.

Batten already runs TypeScript (compiled to JavaScript) for applications. A
`batten.bundle/2` release carries `worker.mjs`, and `AppWorkerPostgres` runs it with
Node for each call (CONTRACT-015). That worker is pure: it gets a snapshot and returns a
read result or a typed row change, with no capabilities.

The first consumer that needs this is UX Builder Studio, which is moving its own backend
onto a Batten host. Its operations that need code (saving a version, running an app's
checks on sample data, planning a release, capturing a brand from a website) are built
on a JavaScript library. The same library compiles the studio's apps into the
`worker.mjs` above, and the studio's browser uses it to read definitions and rules.
Python hooks would need a second implementation of that library, and the two copies
would have to agree.

SD-003 stays the direction. Declarations come first, and hooks are the escape hatch.
This design changes which languages the escape hatch accepts, not how much an
application should need it.

## What does not change

A TypeScript hook is a hook. Everything `HookedExecution` guarantees still holds:

- the release names hooks by operation, and the host refuses a hook for an operation it
  doesn't admit (`compose`);
- the operator admits the code; nothing in a release runs because the release says so;
- a hook runs only inside a live scope (`no_scope` otherwise) and after the host has
  admitted the call, checked identity and opened audit;
- the hook reaches capabilities only through the context bound to the call's scope, so
  the permission ledger, audit frames and limits apply to every capability call exactly
  as they do for a Python hook;
- the host's timeout and failure handling apply;
- `proceed()` runs the wrapped execution once at most.

## Design

### 1. A TypeScript hook is a Python `Hook` adapter

`NodeHook` implements the existing `Hook` signature. `with_hooks`, `compose`, both hosts
and job execution need no change: they see a `Hook` like any other. A job whose function
is a hooked operation runs the TypeScript hook through the same composition, as SD-002
already requires for Python hooks.

```python
hooks = {"save-version": node_hook(module=Path("hooks/save-version.mjs"), sha256="…")}
```

`node_hook` lives in `batten-local` (it starts an OS process). The portable package
gains nothing but a protocol description.

### 2. Where the code comes from, and who admits it

The module is an ES module compiled ahead of time (`.mjs`). It uses Node's standard
library only. Under CONTRACT-003 any third-party dependency is a platform extension that
needs owner approval and a pinned closure, so a hook that needs one must bundle it and go
through that process.

The bytes can arrive two ways, and both end at the same check:

- **In the release.** The bundle carries the module under `hooks/` and pins it in
  `prepared.json` by SHA-256, as it already pins `worker.mjs`. This is what CONTRACT-003
  asks for: application-local code inside the digest-covered artifact inventory.
- **From the operator.** The operator's code or profile names a file on the host.

Either way, the operator admits each hook as an operation name and a SHA-256. The host
hashes the module before every start and refuses on a mismatch. The admitted set must
equal the release's declared hook names exactly, as on Databricks today (SD-002). Bytes
in a release are inert data until an operator admits that digest.

> **For maintainers:** SD-002 says "the release never carries hook code". That holds for
> Python, where carrying code means importing it. Carrying a TypeScript module in the
> release and admitting it by digest is CONTRACT-003's model and CONTRACT-015's worker
> model. Is that acceptable, or should TypeScript hooks also come only from the
> operator's side?

### 3. The process and its limits

Each hooked call starts one Node process (`node <runner.mjs> <module>`). This matches
the worker's model, which also starts a process per call. A later slice can add a pool.

- Arguments are fixed by the host, never by the release or the browser.
- The process gets an empty, scrubbed environment and an empty working directory. It
  holds no credentials, because the host attaches them to outbound calls itself (§5).
- Node's permission model (`--permission`) is on, granting read access to the runner and
  the module only. That denies file-system writes, child processes, worker threads and
  native addons. Network access: where the Node version can deny it, the host does; the
  qualification records which versions can. Where Node can't, the trust model is the
  same as for a Python hook (operator-reviewed code), and the capability path is still
  the only way to get a credential.
- Its deadline is the scope's deadline. At the deadline the host kills the process.
- Messages are bounded in size and count per call, from the host's configuration.

### 4. The protocol

Newline-delimited JSON on stdin and stdout, the same transport the worker uses, with
stderr captured into the audit record as a bounded excerpt. All messages carry the
protocol version `batten.hook.node/1`.

| Direction | Message | Meaning |
| --- | --- | --- |
| host → hook | `start` | The call: operation, inputs, actor subject, key, phase. No scope object or lease ID crosses. |
| hook → host | `capability` `{id, capability, method, args}` | One capability call, from the table in §5 |
| host → hook | `result` `{id, ok, value}` or `{id, ok: false, error}` | Its result, or the same error code a Python hook would get |
| hook → host | `proceed` | Run the wrapped execution; at most once |
| host → hook | `proceeded` `{outcome}` | Its `OperationOutcome` |
| hook → host | `done` `{outcome}` | The hook's outcome |

The host dispatches each `capability` message to the same `InvocationContext` method a
Python hook would call. The protocol adds no second path to a provider. Bytes travel as
base64 under the message bound. A larger object goes through the storage capability by
key.

Failure rules:

- **Before `proceed`.** If the process exits, crashes, sends a malformed message or
  passes its deadline, the outcome is `unavailable` (`hook_failed`). Nothing was written.
- **After `proceed` wrote.** If the process then fails, the outcome is `uncertain` with
  `proceed`'s invocation ID. The write happened; the hook's own result is unknown.
- A second `proceed`, an unknown capability or method, or a message over the bound ends
  the process and follows the two rules above.

### 5. The capability table, version 1

The table only exposes what is JSON-safe, and it is versioned with the protocol.

- **Secrets: deliberately absent.** No secret value crosses into the process. A
  connection already attaches its credential on the host side (CONTRACT-029), so a
  TypeScript hook uses secrets only through egress. This is stricter than a Python hook,
  which can call `reveal()`.

| Capability | Methods (Python equivalents) |
| --- | --- |
| egress | `connection(id).request(method, path, query, json, headers)` → status, headers, JSON or text |
| storage | `storage(resource)` put, get, list, delete (bytes as base64 under the bound) |
| jobs | `job(id).start(inputs, run_key)`, `runs(limit)`; run `status`, `cancel` |
| models | `alias(id).complete(...)` |
| browser | `source(id).render(...)` → bytes, or a storage key |
| notify | send through a declared channel |
| realtime | publish to a declared channel |
| assets | plan (read-only), as for Python hooks |

Ontology, catalog, graph, vectors, services and messaging follow in a later version of
the table, once a consumer needs them.

A types package (`.d.ts`) in this repository describes `Call`, `Context`, `Outcome` and
`Proceed` for authors. The runner and the types are versioned with the protocol.

### 6. Placement

| Host | Node available | Plan |
| --- | --- | --- |
| Local host | Already required for `umf.app.local-postgres/1` | Slice 1 |
| Databricks host | To verify on the Apps runtime image (no worker runs there today) | A probe, then slice 3 |

The host refuses to start when hooks are admitted and the pinned Node can't be found. It
never falls back to running without a hook.

## Alternatives considered

- **Python only.** Works today. It means a second implementation of logic that already
  exists in JavaScript, and Batten already runs that JavaScript as the worker.
- **An embedded JavaScript engine inside the Python process** (a V8 or QuickJS binding).
  This adds a native third-party dependency, which is an exceptional platform extension
  under CONTRACT-003. Containment would also be harder than with a separate process.
- **Letting the bundled worker call capabilities.** This blurs the worker's guarantee
  that it is a pure function with no capabilities. A hook is the right construct, so it
  should keep its own process.
- **WebAssembly components.** A possible later target for several languages. No current
  consumer needs it.

## Slices

1. `node_hook`, the runner, protocol version 1 with egress, storage and jobs, local host
   only. Tests: the existing Python hook tests ported to run against `NodeHook`
   (scope-bound context, `no_scope`, `proceed` once, audit frames, a refused capability,
   a deadline, a crash before and after `proceed`), plus a digest mismatch.
2. models, browser, notify, realtime and assets in the table; the `.d.ts` package.
3. A Databricks Apps probe for Node, then admission on the Databricks host.
4. A process pool, if per-call start-up cost matters in practice.

## Depends on

- #37 (the local host's HTTP route opens a scope per call). Without it, no hook runs on a
  browser's call to the local host.

## Questions for maintainers

1. Can the module travel in the release, pinned and admitted by digest (§2)?
2. Is excluding secrets from the version 1 table (§5) the right call?
3. On a crash after `proceed`, is `uncertain` right, or should the host return
   `proceed`'s outcome when the hook had not yet replied?
