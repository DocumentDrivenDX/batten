"""Run the studio records on the local host: PostgreSQL 18 through pgserver, one Python
process, no worker."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from batten.asgi import AppListing
from batten.contracts import ArtifactRef, OperationCall
from batten.hosting.local import LocalApplication, LocalRuntime, LocalSettings

from .hooks import HOOKS
from .model import BATCH_TABLES, CONFIGURATION, model
from .operations import DECLARED, StudioRecords

HERE = Path(__file__).resolve().parent
PEOPLE = {"ana": "builder", "ben": "builder", "cam": "member"}
COMMANDS = [
    "list_teams",
    "list_members",
    "list_apps",
    "list_versions",
    "get_team",
    "find_version",
    "insert_team",
    "insert_app",
    "insert_version",
]
OPERATIONS = [operation.id for operation in DECLARED] + [
    f"tables.{c}" for c in COMMANDS
]


def application(model_path: Path, assets: Path) -> LocalApplication:
    digest = hashlib.sha256(model_path.read_bytes())
    for name in ("operations.py", "hooks.py", "model.py"):
        digest.update((HERE / name).read_bytes())
    return LocalApplication(
        AppListing(
            "studio-records",
            "Studio records",
            "Teams, apps and versions.",
            "thumbnail.svg",
        ),
        ArtifactRef("studio-records", digest.hexdigest()),
        model_path,
        assets,
        DECLARED,
        {
            subject: {"profile": {"name": subject}, "operations": OPERATIONS}
            for subject in PEOPLE
        },
        {subject: f"studio_{subject}" for subject in PEOPLE},
        {"studio-builders": [s for s, kind in PEOPLE.items() if kind == "builder"]},
        CONFIGURATION,
        StudioRecords,
        capability_settings={"batch_tables": BATCH_TABLES},
        hooks=HOOKS,
    )


def settings(data: Path) -> LocalSettings:
    return LocalSettings(data, 8821, 4, 30.0, 1_048_576, 16, 3600.0)


def starter(app: str, name: str) -> str:
    return json.dumps({
        "umf": "0.10.0",
        "id": app,
        "title": name,
        "vocabularies": {"umf.app": {"version": "0.1.0"}},
        "modules": [{"id": "app", "namespace": f"studio.{app}", "elements": []}],
        "extensions": {
            "umf.app": {"name": name, "roles": [{"id": "member", "name": "Member"}]}
        },
    })


async def scenario(data: Path) -> list[dict[str, object]]:
    with TemporaryDirectory(prefix="studio-records-") as temp:
        model_path = Path(temp) / "studio.umf.json"
        model_path.write_text(json.dumps(model()))
        assets = Path(temp) / "web"
        assets.mkdir()
        (assets / "thumbnail.svg").write_text(
            "<svg xmlns='http://www.w3.org/2000/svg'/>"
        )
        definition = application(model_path, assets)
        runtime = LocalRuntime(definition, settings(data))
        if not (data / "pgdata").exists():
            await runtime.initialize()
            await runtime.aclose()
            runtime = LocalRuntime(definition, settings(data))
        await runtime.open()
        try:
            await runtime.host.start()
            if not await runtime.host.admit(definition.artifact):
                raise RuntimeError("admission refused")
            return await steps(runtime)
        finally:
            await runtime.aclose()


async def steps(runtime: LocalRuntime) -> list[dict[str, object]]:
    log: list[dict[str, object]] = []

    async def call(person: str, operation: str, **inputs: str) -> Mapping[str, object]:
        actor = runtime.identities.resolve(runtime.identities.login(person))
        assert actor is not None
        mutation = runtime.host.operations[operation].mutation
        outcome = await runtime.host.invoke_scoped(
            OperationCall(operation, inputs, actor, str(uuid4()) if mutation else None)
        )
        log.append({"as": person, "operation": operation, **asdict(outcome)})
        return outcome.result

    team = (await call("ana", "create_team", name="Platform"))["team"]
    app = (await call("ana", "register_app", team=str(team), name="Timesheets"))["app"]
    await call(
        "ana",
        "save_version",
        app=str(app),
        summary="Created Timesheets",
        document=starter(str(app), "Timesheets"),
    )
    await call(
        "ana", "save_version", app=str(app), summary="Not a document", document="{}"
    )
    await call("ben", "register_app", team=str(team), name="Not my team")
    await call(
        "ben",
        "save_version",
        app=str(app),
        summary="Someone else's app",
        document=starter(str(app), "Timesheets"),
    )
    await call("ana", "studio_page")
    await call("ben", "studio_page")
    await call("ana", "versions", app=str(app))
    return log


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fabricated studio records on the local host"
    )
    parser.add_argument("--data", type=Path, default=Path(".local/studio-records"))
    args = parser.parse_args()
    for entry in asyncio.run(scenario(args.data.resolve())):
        print(json.dumps(entry))


if __name__ == "__main__":
    main()
