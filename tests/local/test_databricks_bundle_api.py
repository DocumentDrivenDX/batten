"""The real `BundleApi` driven through a fake REST client and a fake CLI. The endpoint shapes
are assumptions a dev-workspace run confirms; these tests pin what this code sends."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from batten.hosting.databricks._bundle import WorkspaceApi
from batten.platform.databricks import Marker


class Rest:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.calls: list[tuple[str, str]] = []
        self.polls = 0
        self.last: dict[str, object] = {}
        self.routes = {
            "/api/2.0/workspace/import": self.put,
            "/api/2.0/workspace/export": self.get,
            "/api/2.0/workspace/list": lambda d: {
                "objects": [{"object_type": "DIRECTORY", "path": "/r/pkg"}]
            },
            "/api/2.1/jobs/get": self.job,
            "/api/2.1/unity-catalog/tables/lab.s.t": lambda d: {
                "columns": [{"name": "id"}, {"name": "name"}]
            },
            "/api/2.1/unity-catalog/effective-permissions/table/lab.s.t": lambda d: {
                "privilege_assignments": [{"privileges": [{"privilege": "SELECT"}]}]
            },
            "/api/2.0/preview/scim/v2/Me": lambda d: {"userName": "app-sp"},
            "/api/2.1/jobs/run-now": self.run_now,
            "/api/2.1/jobs/runs/get": self.run_state,
        }

    def __call__(self, method, path, data):
        self.calls.append((method, path))
        return self.routes.get(path, lambda d: {})(dict(data or {}))

    def put(self, data):
        self.files[data["path"]] = data["content"]
        return {}

    def get(self, data):
        if data["path"] not in self.files:
            raise LookupError(data["path"])
        return {"content": self.files[data["path"]]}

    def job(self, data):
        if data["job_id"] == "gone":
            raise LookupError("job")
        return {"settings": {"name": "j"}}

    def run_now(self, data):
        self.last = data
        return {"run_id": 7}

    def run_state(self, data):
        self.polls += 1
        life = "RUNNING" if self.polls < 2 else "TERMINATED"
        return {
            "run_id": 7,
            "state": {"life_cycle_state": life, "result_state": "SUCCESS"},
        }


async def test_markers_resources_and_securables_round_trip(tmp_path: Path) -> None:
    rest = Rest()
    api = WorkspaceApi(rest, profile="p", stage=tmp_path)
    marker = Marker("d1", "op", {"jobs.j": "5"}, {"jobs.j": "f"}, ("init",))
    await api.write_marker("/r/pkg", marker)
    assert await api.read_marker("/r/pkg") == marker
    assert await api.read_marker("/r/other") is None
    assert (await api.packages("/r")) == {"pkg": marker}
    live = await api.resources({"jobs.j": "5", "jobs.k": "gone"})
    assert live["jobs.j"] is not None and live["jobs.k"] is None
    assert await api.exists("uc:table:lab.s.t") and not await api.exists("job:gone")
    assert await api.columns("uc:table:lab.s.t") == ("id", "name")
    assert await api.effective("uc:table:lab.s.t") == {"SELECT"}
    assert not any(method == "DELETE" for method, _ in rest.calls)


async def test_a_job_run_is_idempotent_by_token_and_waits_for_the_end(
    tmp_path: Path,
) -> None:
    rest = Rest()
    api = WorkspaceApi(
        rest, profile="p", stage=tmp_path, sleep=lambda _s: None, poll_seconds=0
    )
    state = await api.run_job("5", "req/pkg/init")
    assert state.result == "succeeded" and rest.polls == 2
    token = rest.last["idempotency_token"]
    await api.run_job("5", "req/pkg/init")
    assert rest.last["idempotency_token"] == token


async def test_deploy_runs_the_pinned_cli_in_the_staged_bundle(tmp_path: Path) -> None:
    seen: list[tuple[list[str], Path]] = []

    def cli(argv: list[str], cwd: Path) -> str:
        seen.append((argv, cwd))
        return json.dumps({
            "resources": {"jobs": {"j": {"id": "5"}}, "tables": {"t": {"id": "x"}}}
        })

    api = WorkspaceApi(Rest(), profile="dev", stage=tmp_path, cli=cli)
    await api.write_tree("/r/pkg", {"reviews/databricks.yml": b"{}"})
    op = await api.deploy_bundle("/r/pkg", "dev")
    assert op.resources == {"jobs.j": "5"}  # only the kinds Batten owns
    assert [a[:3] for a, _ in seen] == [["databricks", "--profile", "dev"]] * 2
    assert seen[0][0][3:] == ["bundle", "deploy", "-t", "dev"]
    assert seen[0][1].name == "reviews"


def test_the_cli_builds_its_operator_from_a_file_and_reads_the_declared_sources(
    tmp_path: Path,
) -> None:
    from batten.hosting.databricks._platform_cli import (
        arguments,
        operator_from,
        read_sources,
    )
    from batten.platform import parse_manifest

    lab = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "examples/capability-lab/capability-lab.operator.json"
        ).read_text()
    )["platform_databricks"]
    (tmp_path / "reviews").mkdir()
    for name, text in lab["files"].items():
        (tmp_path / name).write_text(text)
    manifest = parse_manifest(lab["manifest"])
    sources = read_sources(tmp_path, manifest)
    file = tmp_path / "operator.json"
    keys = ("root_path", "target", "catalogs", "outputs", "access_map", "readiness")
    file.write_text(
        json.dumps({
            "binding": {**{k: lab[k] for k in keys}, "environment": "lab"},
            "externals": lab["externals"],
        })
    )
    built = operator_from(file, b"k" * 32, sources, Rest(), "dev")
    assert built.binding.catalogs == frozenset({"lab"}) and set(built.inventory) == set(
        sources
    )
    args = arguments([
        "plan",
        "b",
        "d",
        "--operator",
        "o",
        "--sources",
        "s",
        "--initiator",
        "a",
        "--deployer",
        "b",
    ])
    assert args.action == "plan" and args.approve == "create,update"


def served(body: Mapping[str, object]):
    return lambda _data: dict(body)


async def test_a_schema_or_volume_fingerprint_ignores_the_timestamps_the_platform_moves() -> (
    None
):
    bodies: dict[str, dict[str, object]] = {
        "/api/2.1/unity-catalog/schemas/lab.s": {
            "name": "s",
            "catalog_name": "lab",
            "owner": "ana",
            "updated_at": 1,
            "updated_by": "x",
        },
        "/api/2.1/unity-catalog/volumes/lab.s.v": {"name": "v", "updated_at": 1},
    }
    rest = Rest()
    for path, body in bodies.items():
        rest.routes[path] = served(body)
    api = WorkspaceApi(rest, profile="p")
    found = {"schemas.s": "lab.s", "volumes.v": "lab.s.v"}
    before = await api.resources(found)
    for body in bodies.values():
        body["updated_at"], body["updated_by"] = 2, "y"
    after = await api.resources(found)
    assert before == after and all(state is not None for state in after.values())
    for field, value in (
        ("owner", "bob"),
        ("properties", {"k": "v"}),
        ("storage_root", "abfss://x"),
    ):
        bodies["/api/2.1/unity-catalog/schemas/lab.s"][field] = value
        assert (await api.resources(found))["schemas.s"] != before["schemas.s"]
        del bodies["/api/2.1/unity-catalog/schemas/lab.s"][field]
        bodies["/api/2.1/unity-catalog/schemas/lab.s"]["owner"] = "ana"
