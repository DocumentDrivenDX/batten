"""The lab's pinned tool: fabricated pins on a runner that stands in for the local one."""

from batten.capabilities import ExecutablesBindingConfig
from batten.executables import Asset, Finished, Job, ToolBinding


class Runner:
    network_denied = True

    async def run(self, job: Job) -> Finished:
        return Finished(0, b"2\n", b"", False, (("count.txt", b"2"),))

    async def kill(self, job_id: str) -> None:
        return None


def executables_binding() -> ExecutablesBindingConfig:
    return ExecutablesBindingConfig({
        "word-count": ToolBinding(
            Runner(),
            "/opt/lab/bun",
            "c" * 64,
            "ops",
            ("{tool}/count.js",),
            {"count.js": Asset("/opt/lab/count.js", "d" * 64)},
        )
    })
