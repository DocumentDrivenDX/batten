---
ddx:
  id: CONTRACT-037
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
    - id: CONTRACT-025
      kind: informed_by
    - id: CONTRACT-029
      kind: informed_by
  schemas:
    - id: batten.executables.settings
      version: "0.1.0"
      title: Pinned executables requirement settings
      path: docs/helix/02-design/schemas/pinned-executables.schema.json
      schemaFormat: json-schema
---

# CONTRACT-037: Pinned executables

**Contract ID**: CONTRACT-037
**Type**: host capability, client built in `batten.executables`; local provider `batten.pinned`
**Version**: 0.1.0; capability `batten.executables/1`
**Related**: CONTRACT-003/004; CONTRACT-021 (a run may call it); CONTRACT-025 (the same
approval shape); CONTRACT-027 (ledger key); CONTRACT-029 (network goes through egress)

## Status

Built in `batten.executables` with a local provider in `batten.pinned`; see
[the guide](../../guide/developer/pinned-executables.md). The client, admission, the
operator's approval, limits, concurrency, refusals, audit and the permission ledger key
`executables/tool/<id>` are tested against a fake runner. The local provider is tested with
a real pinned Bun: on macOS the network is denied by `sandbox-exec` and writes outside the run
directory are refused. On Linux the runner uses a new network namespace through `unshare`,
which needs unprivileged user namespaces; where the kernel refuses them the runner reports no
isolation and the network test is skipped. Writes are not confined on Linux. `HostCapabilities`
admits and serves the capability when a host passes a binding; neither the local host nor the
Databricks host builds one yet, so both refuse to start an application that declares one.

## Purpose

Run a program that is not Python, such as a JavaScript tool under Bun, on a directory of
files the application supplies, and give back what it printed and what it wrote. The
operator pins the program by digest. The first user is an authoring application that runs a
command-line evidence tool on a disposable copy of a project.

## Trust Model

The program and its inputs are treated as untrusted code and data the operator runs on
purpose. The application author is also untrusted. Therefore:

- A manifest only **requests** a tool by id. It never names a path, a digest, a host or a
  backend.
- The operator **approves** each tool by binding it (CONTRACT-004): the executable's path
  and sha256, any support files (assets) by path and sha256, the ceilings, and who
  approved it. An unbound or unapproved tool is refused at admission and the application
  cannot start with it.
- The program never reaches the network. If it needs something from the network, the
  application fetches it through `batten.network.egress/1` and passes the bytes in as a
  file. Version 1 has no network grant.
- The boundary is the provider's operating-system sandbox, not this library. The library
  enforces the contract and refuses to run without a runner the operator declared. A
  runner that cannot deny the network is refused unless the operator approves running it
  unisolated, by name, in the binding.

Threats: a program that is not the one approved (a replaced file, a changed asset); network
access, local services included; writes outside its directory; reading the host's
environment and credentials; processes left running; resource exhaustion; output used as a
carrier; and a path in the inputs that escapes the directory.

## Scope and Boundaries

Version 1 runs one approved executable per call, with a fixed argument prefix from the
declaration and arguments from the caller, in a fresh directory holding exactly the
caller's files, and returns the exit code, standard output, standard error and the files
the run created or changed. Out of version 1: network grants, a long-running process,
interactive input, programs on the host's `PATH` that are not pinned, memory and CPU
ceilings, and confining reads.

A non-zero exit code is a result, not an error: a checker that finds problems exits
non-zero and the caller reads its output.

## Normative Surface

`pinned-executables.schema.json` owns the serialized settings shape.

### Declaration (a request)

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.executables, version: '1'}`, under the key `executables`. `tools` lists
`{id, args?, timeout_ms?}`:

- `id` names the tool; the binding approves it by this id.
- `args` is a fixed prefix placed before the caller's arguments. An entry that begins with
  `{tool}/` names an asset of the binding; the runner replaces `{tool}` with the read-only
  directory that holds the assets. Every asset an entry names must be bound.
- `timeout_ms` may lower, never raise, the operator's wall-clock ceiling.

### Binding (the approval)

The operator binds each tool:

| Binding field | Meaning |
| --- | --- |
| `runner` | The declared provider. Required; no default. |
| `executable`, `sha256` | Absolute path of the program and the sha256 it must have. |
| `assets` | Name to `{path, sha256}` for support files, such as a script bundle. |
| `limits` | Ceilings the declaration may lower and never raise (below). |
| `unisolated` | `true` only when the operator accepts a runner that cannot deny the network. |
| `approved_by`, `approved_at` | The operator identity and time, recorded in audit. |

### Client

`batten.executables.tool(context, id)` returns a `Tool`.
`Tool.run(args=(), *, files={}, stdin=b"")` returns `Ran(exit_code, stdout, stderr,
stderr_truncated, files, removed, skipped, duration_ms)`. `files` maps relative paths to
bytes. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. **Pinned.** Immediately before the program starts, the runner hashes the executable file
   and refuses with `unavailable` if it differs from the pin. Each asset is read once,
   hashed, and the bytes that matched are the bytes written into the run; a changed asset
   is refused the same way.
2. **Materialized.** Each run gets a new directory: `tool/` (the assets, read-only),
   `work/` (the caller's files and the working directory), and private `home/` and `tmp/`.
   Input paths are relative POSIX paths with no empty, `.` or `..` part, no backslash, no
   NUL and no leading `/`. A path that is both a file and a directory is refused. The
   directory is removed after the run, whatever the outcome.
3. **No ambient environment.** The program starts with only `HOME`, `TMPDIR`, `PATH` (the
   `tool/` directory) and `LANG`. Nothing of the host's environment reaches it.
4. **No network.** The runner denies every socket, loopback included. On macOS it uses
   `sandbox-exec` and also denies writes outside the run directory. On Linux it starts the
   program in a new network namespace with `unshare`; writes are not confined there.
5. **Bounded.** Wall clock, standard output bytes, standard error bytes (kept to the
   ceiling and marked truncated), input file count and bytes, output file count and bytes,
   argument count and length, and per-tool concurrency. The program runs in its own process
   group; at the end of every run, and on timeout, the runner kills the whole group, so no
   process outlives the call.
6. **Output.** `files` holds every regular file under `work/` that the run created or
   changed; `removed` lists input paths no longer there; `skipped` lists links and other
   non-regular files, which are never followed or returned. Output is returned, not stored
   (`batten.storage.objects/1` stores).
7. **Audit.** Record the tool id, the executable's digest, the outcome, the exit code, file
   counts and bytes in and out, the duration and the approver. Never record arguments, file
   names, file contents, standard input or output.

### Limits

| Limit | Default ceiling |
| --- | --- |
| Wall clock per run | 60 s |
| Standard output | 4 MiB |
| Standard error kept | 64 KiB |
| Input files / bytes | 10,000 / 64 MiB |
| Output files / bytes | 10,000 / 64 MiB |
| Arguments | 256, each at most 4,096 characters |
| Concurrent runs per tool | 2 |

### Permission ledger

With a ledger bound (CONTRACT-027), each declared tool asks for `executables/tool/<id>`
with the argument prefix and timeout as params, risk `external`, and every run asks the
ledger again.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Tool not declared, or not approved | `unknown_tool` | No |
| Bad path, argument or size | `invalid_request` | No |
| Timeout, or an output ceiling passed | `run_limit` | Caller decides |
| Pin mismatch, missing file, runner or sandbox unavailable | `unavailable` | Yes, after the operator acts |
| Concurrency ceiling | `backpressure` | Yes |
| Capability not bound | `capability_unavailable` | No |
| Ledger refuses | `permission_denied` | No |

Admission refuses with `unknown_tool` when a declared tool is unbound, its executable is not
an absolute path, a digest is not 64 lowercase hex characters, an argument names an unbound
asset, the approver is missing, or the runner cannot deny the network and the binding does
not say `unisolated`.

## Residual risk

Without a container, the program runs as the host's operating-system user. It can read what
that user can read. On Linux it can also write where that user can write, the pinned
executable included; the next run's pin check then refuses it. Between the pin check and the
start of the program a writer with the host's privileges could replace the file. A process
the program starts in a new session leaves the group and is not killed with it. No memory
or CPU ceiling is enforced. The operator accepts this by approving a tool, and should approve
only programs they are willing to run as the host.

## Open Questions

1. Network grants. Version 1 has none: the caller fetches through egress and passes bytes
   in. Recommendation: keep it that way until a tool cannot work otherwise, then route
   through an egress connection by a host-side proxy, not a raw socket.
2. Programs the tool calls in turn. The evidence tool calls `git`, which is not pinned and
   not on the run's `PATH`. Recommendation: pin `git` as a second approved tool's assets
   only if the tool cannot run without it; otherwise have the tool stop calling it.
3. The Databricks host. An App has no container runtime and may not allow unprivileged
   namespaces; whether rule 4 holds there is unknown until a probe runs on a workspace.
