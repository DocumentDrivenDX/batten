"""Prepare the catalog Workers replay from the verified release and candidate wheels."""

import re
import shutil
from argparse import Namespace
from pathlib import Path

from gate import HERE, command, copy_tree, read, require, sha

WHEELS = frozenset({
    "novirhyza_batten-0.1.0a3-py3-none-any.whl",
    "novirhyza_batten_d1-0.1.0a3-py3-none-any.whl",
    "novirhyza_batten_lintel-0.1.0a3-py3-none-any.whl",
    "novirhyza_batten_storage-0.1.0a3-py3-none-any.whl",
    "lintel_api-0.1.0a8-py3-none-any.whl",
    "uvicorn-0.54.0-py3-none-any.whl",
})

ENTRYPOINT = '''"""Private entrypoint for the catalog Note/Task qualification."""

import fixture
from workers import Response, WorkerEntrypoint, WorkflowEntrypoint

from catalog_worker.replay import Replay

replay = Replay.from_fixture(fixture)


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        return Response("", status=404)


class QualificationWorkflow(WorkflowEntrypoint):
    async def run(self, event, step):
        @step.do("install pinned artifacts and synthetic rows")
        async def install():
            return await replay.setup(self.env.DB)

        @step.do("verify Batten writes join and Relay")
        async def requests():
            return await replay.operations(self.env.DB)

        @step.do("apply and verify prepared migration")
        async def forward():
            return await replay.forward(self.env.DB)

        return {
            **replay.pins(),
            "passed": True,
            "installation": await install(),
            "requests": await requests(),
            "migration": await forward(),
        }
'''


def wheel_pins(wheelhouse: Path, expected_lock: str) -> dict[str, str]:
    lock = wheelhouse / "SHA256SUMS.json"
    require(
        re.fullmatch(r"[0-9a-f]{64}", expected_lock),
        "catalog wheel lock digest required",
    )
    require(
        not lock.is_symlink() and sha(lock) == expected_lock,
        "catalog wheel lock pin differs",
    )
    pins = read(lock)
    require(
        type(pins) is dict and pins.keys() == WHEELS, "catalog wheel inventory differs"
    )
    require(
        {path.name for path in wheelhouse.iterdir()} == WHEELS | {lock.name},
        "unexpected catalog wheelhouse member",
    )
    for name, digest in pins.items():
        path = wheelhouse / name
        require(
            path.is_file() and not path.is_symlink() and sha(path) == digest,
            f"catalog wheel pin differs: {name}",
        )
    return pins


def _install(args: Namespace, packet: Path, stage: Path, pins: dict[str, str]) -> None:
    workers = stage / "workers"
    copy_tree(packet / "workers", workers)
    modules = workers / "python_modules"
    # The release's pure Python dependencies are reused after verifying the
    # original packet. Install the candidate distributions into empty paths.
    for path in (
        modules / "batten",
        modules / "lintel",
        *modules.glob("novirhyza_batten_*.dist-info"),
        *modules.glob("lintel_api-*.dist-info"),
    ):
        shutil.rmtree(path)
    for name in ("main.py", "composition.py", "d1_binding.py", "d1_runtime.py"):
        (workers / name).unlink()
    shutil.copytree(
        HERE / "catalog_worker",
        workers / "catalog_worker",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (workers / "main.py").write_text(ENTRYPOINT)
    requirements = stage / "catalog-wheels.txt"
    requirements.write_text(
        "".join(
            f"{(args.catalog_wheelhouse / name).as_uri()} --hash=sha256:{digest}\n"
            for name, digest in sorted(pins.items())
        )
    )
    command(
        str(args.uv),
        "--no-config",
        "pip",
        "install",
        "--offline",
        "--no-index",
        "--no-deps",
        "--require-hashes",
        "--only-binary",
        ":all:",
        "--target",
        str(modules),
        "--requirements",
        str(requirements),
    )


def qualify(
    args: Namespace, packet: Path, work: Path, run_id: str, *, verify_only: bool
) -> dict[str, object]:
    require(
        args.catalog_wheelhouse and args.catalog_lock_sha256,
        "catalog wheelhouse and lock pin required",
    )
    args.catalog_wheelhouse = args.catalog_wheelhouse.resolve(strict=True)
    pins = wheel_pins(args.catalog_wheelhouse, args.catalog_lock_sha256)
    stage = work / "catalog-packet"
    _install(args, packet, stage, pins)
    result: dict[str, object] = {
        "wheelLockSha256": args.catalog_lock_sha256,
        "wheels": pins,
    }
    if not verify_only:
        from cloud import workers

        deployed = workers(args, stage, work / "worker-deployment", run_id)
        require(
            deployed["requests"]["auditedWrites"] == 4,
            "catalog mutation audit proof differs",
        )
        require(
            deployed["migration"]["rollbackVerified"],
            "catalog migration rollback proof differs",
        )
        result["deployment"] = deployed
    return result
