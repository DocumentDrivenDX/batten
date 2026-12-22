# Pinned executables

`batten.executables` implements `batten.executables/1`
([CONTRACT-037](../../02-design/contracts/CONTRACT-037-pinned-executables.md)): an application runs
a program that is not Python, such as a JavaScript tool under Bun, on a directory of its own files,
and reads back what the program printed and wrote. The operator pins the program by sha256.

**What exists today.** The client and its rules ship in `batten.executables`, and the local runner
ships in `batten.pinned`. `HostCapabilities` admits and serves the capability when a host passes a
binding (`ExecutablesBindingConfig`), but neither the local host nor the Databricks host builds one
yet, so both refuse to start an application that declares `executables`. Only Python hooks reach it.

## Declare

```python
settings = {
    "executables": {
        "tools": [{"id": "stemma", "args": ["{tool}/stemma.js"], "timeout_ms": 30000}]
    }
}
```

`args` is a fixed prefix. `{tool}/<name>` names a support file the operator pins (an asset); the
runner puts the assets in a read-only directory and replaces `{tool}` with its path. `timeout_ms` can
only lower the operator's ceiling. The declaration names no path, digest or host. With a permission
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
        {"stemma.js": Asset("/opt/tools/stemma.js", "<sha256 of stemma.js>")},
    )
})
```

Record the digests when you install the files (`digest_of(path)` computes one); do not compute them
at start-up from whatever is there. `LocalRunner()` uses `sandbox-exec` on macOS and `unshare` on
Linux to keep the program off the network. Where neither works (`runner.isolation.kind == "none"`)
admission refuses the tool unless the binding sets `unisolated=True`.

## Use

```python
from batten.executables import tool

async def check_project(call, context, proceed):
    ran = await tool(context, "stemma").run(
        ["check", "--format", "json"],
        files={"project/records/a.yml": record_bytes},
    )
    report = json.loads(ran.stdout)
    return OperationOutcome("succeeded", call.key or "", {"exit": ran.exit_code, "report": report})
```

- **A non-zero exit is a result.** A checker that finds problems exits non-zero; read `exit_code`.
- **Files in, files out.** `files` maps relative paths to bytes. `Ran.files` holds the files the run
  created or changed, `removed` the inputs it deleted, and `skipped` links and other non-regular files,
  which are never followed.
- **No network.** The program cannot open a socket, loopback included. Fetch through
  `context.egress()` and pass the bytes in as a file.
- **Nothing of the host.** The program sees only `HOME`, `TMPDIR`, `PATH` (the assets' directory) and
  `LANG`, and its working directory holds only your files.
- **Nothing outlives the call.** The program's process group is killed when it exits and on timeout,
  and its directory is removed.

`ExecutableError.code` is `unknown_tool`, `invalid_request`, `run_limit`, `unavailable`,
`backpressure`, `capability_unavailable`, `permission_denied` or `audit_unavailable`.

## Limits

Wall clock 60 s, standard output 4 MiB (more is `run_limit`), standard error 64 KiB kept, 10,000 input
and output files and 64 MiB each way, 256 arguments of at most 4,096 characters, and 2 runs at once per
tool. The operator sets them in `ToolBinding.limits`.

## What is not covered

On Linux writes are not confined to the run directory. No memory or CPU ceiling is enforced. A process
the program starts in a new session escapes the group kill. A program the tool calls in turn (such as
`git`) is not on `PATH` unless it is pinned as an asset. See the contract's residual risk and open
questions.
