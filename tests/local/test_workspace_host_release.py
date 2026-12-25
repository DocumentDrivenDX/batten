from __future__ import annotations

import json
from pathlib import Path

from batten.hosting.databricks._deployment import load
from host_locks import OWN
from workspace_host_build import Person, prepared_release

ENDPOINT = "projects/p/branches/b/endpoints/e"


def test_the_workspace_host_release_prepares_and_loads(tmp_path: Path) -> None:
    folder = tmp_path / "stage"
    (folder / "wheels").mkdir(parents=True)
    for name in OWN:
        wheel = f"{name.replace('-', '_')}-0.1.0a5-py3-none-any.whl"
        (folder / "wheels" / wheel).write_bytes(name.encode())
    person = Person("person@example.org", "1@2")
    digest = prepared_release(
        folder, person, ENDPOINT, "db.example.net", "postgres:p/ledger"
    )
    deployment = load(folder / "deployment", folder / "app.bab", digest)
    assert deployment.resource == "postgres:p/ledger"
    assert deployment.operation_names == ("read", "write")
    application = json.loads((folder / "deployment/application.umf.json").read_text())
    declared = application["extensions"]["batten.application"]
    assert {w["name"] for w in declared["wheels"]} == set(OWN)
    assert (folder / "requirements.txt").is_file()
