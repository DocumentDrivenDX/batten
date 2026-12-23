# Pinned executables

`batten.executables` implements `batten.executables/1`
([CONTRACT-040](../../02-design/contracts/CONTRACT-040-pinned-executables.md)): an application runs
a program that is not Python, such as a JavaScript tool under Bun, on a directory of its own files,
and reads back what the program printed and wrote. The operator pins the program by sha256.

**What exists today.** The client and its rules ship in `batten.executables`, and the local runner
ships in `batten.pinned`. `HostCapabilities` admits and serves the capability when a host passes a
binding (`ExecutablesBindingConfig`), but neither the local host nor the Databricks host builds one
yet, so both refuse to start an application that declares `executables`. Only Python hooks reach it.

**Not planned for hosts.**
[SD-037](../../02-design/solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md) rules that a
host starts no interpreter of another language, so no host is to build a binding. Whether these
modules are removed or kept as unbound library code is open.

## Declare

```python
settings = {
    "executables": {
        "tools": [{"id": "stemma", "args": ["{tool}/stemma.js"], "timeout_ms": 30000}]
    }
}
```

`args` is the prefix, and it must be exactly the one the operator approves: under an interpreter the
prefix decides which program runs. `{tool}/<name>` names a support file the operator pins (an asset);
the runner puts the assets in a read-only directory and replaces `{tool}` with its path. `timeout_ms`
can only lower the operator's ceiling. The declaration names no path, digest or host. With a permission
ledger each tool is the request `executables/tool/<id>` (risk `external`).

## Approve (the operator)

```python
from batten.capabilities import ExecutablesBindingConfig
from batten.executables import Asset, ToolBinding
from batten.pinned import LocalRunner, digest_of

runner = LocalRunner()
binding = ExecutablesBindingConfig({
    "stemma": ToolBinding(
        runner,
        "/opt/tools/bun",
        "<sha256 of /opt/tools/bun>",
        "operator",
        ("{tool}/stemma.js",),
        {"stemma.js": Asset("/opt/tools/stemma.js", "<sha256 of stemma.js>")},
    )
})
```

Record the digests when you install the files (`digest_of(path)` computes one); do not compute them
at start-up from whatever is there. The runner copies each pinned file into the run while hashing it,
and runs the copy. `LocalRunner()` uses `sandbox-exec` on macOS and `unshare` on Linux. Where neither
works (`runner.isolation.kind == "none"`) admission refuses the tool unless the binding sets
`unisolated=True`.

**What the program can still see.** On macOS the sandbox hides other processes' environment, the
host's included, and files outside system directories and the run. On Linux it can read and write the host user's files and reach a Unix socket by its path,
such as a local database socket; run the host as a user that owns nothing else. See rule 4 and the
residual risk in the contract.

## Use

```python
from batten.executables import tool

async def check_project(call, context, proceed):
    ran = await tool(context, "stemma").run(
        ["check", "{work}/project", "--format", "json"],
        files={"project/records/a.yml": record_bytes},
    )
    report = json.loads(ran.stdout)
    return OperationOutcome("succeeded", call.key or "", {"exit": ran.exit_code, "report": report})
```

- **A non-zero exit is a result.** A checker that finds problems exits non-zero; read `exit_code`.
- **Files in, files out.** `files` maps relative paths to bytes. `Ran.files` holds the files the run
  created or changed, `removed` the inputs it deleted, and `skipped` links and other non-regular files,
  which are never followed.
- **Your files are not the working directory.** The program starts in an empty private directory, so
  a `bunfig.toml` or `.env` among your files configures nothing. Name your files' directory with
  `{work}`, as above.
- **No network.** The program cannot open a socket. Fetch through `context.egress()` and pass the
  bytes in as a file.
- **Four environment variables.** `HOME`, `TMPDIR`, `PATH` (the assets' directory) and `LANG`.
- **What outlives the call.** The program's process group is killed when it exits and on timeout, and
  its directory is removed. On Linux a process the program detaches dies too. On macOS a process the
  program starts in a new session can outlive the call.

`ExecutableError.code` is `unknown_tool`, `invalid_request`, `run_limit`, `unavailable`,
`backpressure`, `capability_unavailable`, `permission_denied` or `audit_unavailable`.

## Limits

Wall clock 60 s, standard output 4 MiB (more is `run_limit`), standard error 64 KiB kept, 10,000 input
and output files and 64 MiB each way, 256 arguments of at most 4,096 characters, and 2 runs at once per
tool. The operator sets them in `ToolBinding.limits`.

## What is not covered

On macOS a detached process can outlive the call. On Linux the host user's files and path-named Unix sockets are reachable. No memory, CPU or disk ceiling
is enforced. A program the tool calls in turn (such as `git`) is not on `PATH` unless it is pinned as
an asset. See the contract's residual risk and open questions.
