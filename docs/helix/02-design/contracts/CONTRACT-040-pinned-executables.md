---
ddx:
  id: CONTRACT-040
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

# CONTRACT-040: Pinned executables

**Contract ID**: CONTRACT-040
**Type**: host capability, client built in `batten.executables`; local provider `batten.pinned`
**Version**: 0.1.0; capability `batten.executables/1`
**Related**: CONTRACT-003/004; CONTRACT-021 (a run may call it); CONTRACT-025 (the same
approval shape); CONTRACT-027 (ledger key); CONTRACT-029 (network goes through egress)

## Status

**Not planned for hosts.**
[SD-037](../solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md) rules
that a Batten host is one Python process and starts no interpreter of another language. No host
builds a binding for this capability and none is to be built, on the local host or on
Databricks. The rest of this contract describes the modules that ship. Whether they are
removed or kept as unbound library code is open in SD-037.

The capability is `designed` in [SERVICES](../../../SERVICES.md) until a host serves it. Its
modules ship: the client in `batten.executables` and the local runner in `batten.pinned`; see
[the guide](../../guide/developer/pinned-executables.md). The client, admission, the
operator's approval of the exact prefix, limits, concurrency, refusals, audit and the
permission ledger key `executables/tool/<id>` are tested against a fake runner. The local
runner is tested with a real pinned Bun on Linux with `unshare` in every pull request: the CI
check job lifts `kernel.apparmor_restrict_unprivileged_userns` on its Ubuntu 24.04 runner for
the rest of the check job and fails if the isolation tests skip, so network denial, the hidden host and the
detached child are shown on Linux there. CI has no macOS runner: the `sandbox-exec` isolation is
run by hand on macOS, and CI checks only the profile text. `HostCapabilities` admits and serves the
capability when a host passes a binding; neither the local host nor the Databricks host
builds one yet, so both refuse to start an application that declares one.

## Purpose

Run a program that is not Python, such as a JavaScript tool under Bun, on a directory of
files the application supplies, and give back what it printed and what it wrote. The
operator pins the program by digest. The first user is an authoring application that runs a
command-line evidence tool on a disposable copy of a project.

## Trust Model

The program and its inputs are treated as untrusted code and data the operator runs on
purpose. The application author is also untrusted. Therefore:

- A manifest only **requests** a tool by id and repeats the prefix the operator approved.
  It never names a path, a digest, a host or a backend.
- The operator **approves** each tool by binding it (CONTRACT-004): the executable's path
  and sha256, any support files (assets) by path and sha256, the **exact argument prefix**,
  the ceilings, and who approved it. Under an interpreter the prefix decides which program
  runs, so a declaration whose prefix differs by one entry is refused at admission. An
  unbound or unapproved tool is refused and the application cannot start with it.
- The caller's files and arguments are data for the approved program. They never become
  the working directory, so an interpreter that reads configuration or environment files
  from its working directory or home (Bun's `bunfig.toml` and `.env`) finds the runner's
  empty directory, not the caller's files. An operator who approves an empty prefix lets
  the caller choose the program.
- The program never reaches the network. If it needs something from the network, the
  application fetches it through `batten.network.egress/1` and passes the bytes in as a
  file. Version 1 has no network grant.
- The boundary is the runner's operating-system sandbox, not this library, and it differs
  by platform (rule 4). A runner that cannot isolate is refused unless the operator approves
  running it unisolated, by name, in the binding.

Threats: a program that is not the one approved (a replaced file, a changed asset, a
different prefix, caller files that configure the interpreter); network access, local
services included; writes outside its directory; reading the host's environment and
credentials; processes left running; resource exhaustion; output used as a carrier; and a
path in the inputs that escapes the directory.

## Scope and Boundaries

Version 1 runs one approved executable per call, with the approved argument prefix and then
the caller's arguments, on a fresh directory holding exactly the caller's files, and returns
the exit code, standard output, standard error and the files the run created or changed.
Out of version 1: network grants, a long-running process, interactive input, programs on the
host's `PATH` that are not pinned, memory, CPU and disk ceilings.

A non-zero exit code is a result, not an error: a checker that finds problems exits
non-zero and the caller reads its output.

## Normative Surface

`pinned-executables.schema.json` owns the serialized settings shape.

### Declaration (a request)

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.executables, version: '1'}`, under the key `executables`. `tools` lists
`{id, args?, timeout_ms?}`:

- `id` names the tool; the binding approves it by this id.
- `args` is the prefix placed before the caller's arguments, and must equal the binding's
  approved `args` exactly. An entry that begins with `{tool}/` names an asset of the
  binding; the runner replaces `{tool}` with the read-only directory that holds the assets.
- `timeout_ms` may lower, never raise, the operator's wall-clock ceiling.

In the prefix and in the caller's arguments, `{work}` alone or followed by `/` names the
directory that holds the caller's files. A caller's argument may not name an asset.

### Binding (the approval)

The operator binds each tool:

| Binding field | Meaning |
| --- | --- |
| `runner` | The declared provider. Required; no default. |
| `executable`, `sha256` | Absolute path of the program and the sha256 it must have. |
| `args` | The exact argument prefix approved. |
| `assets` | Name to `{path, sha256}` for support files, such as a script bundle. |
| `limits` | Ceilings the declaration may lower and never raise (below). |
| `unisolated` | `true` only when the operator accepts a runner that cannot isolate. |
| `approved_by`, `approved_at` | The operator identity and time, recorded in audit. |

### Client

`batten.executables.tool(context, id)` returns a `Tool`.
`Tool.run(args=(), *, files={}, stdin=b"")` returns `Ran(exit_code, stdout, stderr,
stderr_truncated, files, removed, skipped, duration_ms)`. `files` maps relative paths to
bytes. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. **Pinned.** The runner copies the executable and each asset into the run, hashing the
   bytes as it writes them, and refuses with `unavailable` if any differs from its pin. The
   copy is what runs, so a file replaced after the check is never the one started.
2. **Materialized.** Each run gets a new directory: `bin/` (the executable's copy) and
   `tool/` (the assets), both read-only; `work/` (the caller's files); and private, empty
   `home/` (the working directory) and `tmp/`. Input paths are relative POSIX paths with no
   empty, `.` or `..` part, no backslash, no NUL and no leading `/`. A path that is both a
   file and a directory is refused. The directory is removed after the run, whatever the
   outcome, a cancellation while it is being made included.
3. **No ambient environment variables.** The program starts with only `HOME`, `TMPDIR`,
   `PATH` (the `tool/` directory) and `LANG`. What else of the host it can see depends on
   rule 4.
4. **Isolation, by platform.**
   - macOS (`sandbox-exec`): every socket is denied, loopback and Unix sockets included;
     writes are denied outside `work/`, `home/` and `tmp/`; reading the contents of files
     is denied outside system directories and the run; information about other processes,
     and their start-up arguments and environment (the `kern.procargs` sysctls), the host
     process's included, is denied. **Not confined:** a process the program starts in a new
     session can outlive the run (rule 5).
   - Linux (`unshare`): new user, network, pid and mount namespaces with a private `/proc`.
     The network namespace has only a down loopback, so every IP socket fails; other
     processes, the host included, are invisible; a child the program detaches dies with
     the run. **Not confined:** files are readable and writable as the host's user, and a
     Unix socket with a path (a local database socket) is reachable.
   - Where neither works, the runner reports no isolation and admission refuses the tool
     unless the binding says `unisolated`.
5. **Bounded.** Wall clock, standard output bytes (the run is killed as soon as it passes
   the ceiling), standard error bytes (kept to the ceiling and marked truncated), input file
   count and bytes, output file count and bytes (each file's size is checked before it is
   read, and no more than the remaining allowance is read), argument count and length, and
   per-tool concurrency. The program runs in its own process group; at the end of every run,
   and on timeout, the runner kills the whole group. On Linux the pid namespace also ends
   any process that left the group. On macOS a process the program starts in a new session
   leaves the group and can outlive the run.
6. **Output.** `files` holds every regular file under `work/` that the run created or
   changed; `removed` lists input paths no longer there; `skipped` lists links and other
   non-regular files, which are never followed or returned. Output is returned, not stored
   (`batten.storage.objects/1` stores).
7. **Audit.** Record the tool id, the executable's full sha256, the outcome, the exit code,
   file counts and bytes in and out, the duration and the approver. Never record arguments,
   file names, file contents, standard input or output.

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
| Bad path, argument or size; a caller argument that names an asset | `invalid_request` | No |
| Timeout, or an output ceiling passed | `run_limit` | Caller decides |
| Pin mismatch, missing file, runner or sandbox unavailable | `unavailable` | Yes, after the operator acts |
| Concurrency ceiling | `backpressure` | Yes |
| Capability not bound | `capability_unavailable` | No |
| Ledger refuses | `permission_denied` | No |

Admission refuses with `unknown_tool` when a declared tool is unbound, its prefix differs
from the approved one, its executable is not an absolute path, a digest is not 64 lowercase
hex characters, the prefix names an unbound asset, the approver is missing, or the runner
cannot isolate and the binding does not say `unisolated`.

## Residual risk

Without a container the program runs as the host's operating-system user, and what that
exposes depends on the platform (rule 4). On Linux the host user's files and path-named Unix sockets are reachable,
a companion's socket directory and token file (SD-023) included,
and a concurrent run of the same user could rewrite another run's copy of the executable
before it starts; run the host as a user that owns nothing else. On macOS a process the
program starts in a new session can outlive the run. Disk use under `work/`, `home/` and
`tmp/` is bounded only by the wall clock. No memory or CPU ceiling is enforced. The operator
accepts this by approving a tool, and should approve only programs they are willing to run
as the host.

## Open Questions

1. Network grants. Version 1 has none: the caller fetches through egress and passes bytes
   in. Recommendation: keep it that way until a tool cannot work otherwise, then route
   through an egress connection by a host-side proxy, not a raw socket.
2. Programs the tool calls in turn. The evidence tool calls `git`, which is not pinned and
   not on the run's `PATH`. Recommendation: pin `git` as a second approved tool's assets
   only if the tool cannot run without it; otherwise have the tool stop calling it.
3. The Databricks host. Closed by SD-037: not planned. No probe is needed.
4. The working directory. It is never the caller's directory (rule 2), so a tool that works
   on "the project in the current directory" must take the directory as an argument
   (`{work}/project`). Recommendation: the evidence tool accepts a project path, rather than
   the runner offering the caller's directory as the working directory.
5. Linux in CI. Decided: the CI check job runs
   `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` before the
   `tests/executables` tests, which leaves it lifted for the rest of the check job, and fails
   if the isolation tests skip. macOS isolation stays a
   manual run, since CI has no macOS runner.
