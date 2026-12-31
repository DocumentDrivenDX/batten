from __future__ import annotations

import json
from pathlib import Path

import pytest
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import EMBEDDED, load
from batten.hosting.databricks._preparation import prepare
from batten.hosting.databricks._relational import HOSTED, DataBinding
from table_deployment import AUTHORIZATION, RESOURCE, bundle, roster
from test_databricks_jobs_deployment import JOBS, build, identities


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


def test_the_deployment_folder_is_created_when_it_is_missing(tmp_path: Path) -> None:
    archive = bundle(tmp_path / "app.bab", AUTHORIZATION, None)
    people = tmp_path / "identities.json"
    people.write_text(json.dumps(roster()))
    capabilities = tmp_path / "capabilities.json"
    capabilities.write_text(
        json.dumps({
            "stores": {
                "schema": "batten_store",
                "components": ["audit"],
                "sharesApplicationData": True,
            }
        })
    )
    folder = tmp_path / "deployment"
    approval = prepare(
        archive,
        folder,
        people,
        RESOURCE,
        None,
        capabilities,
        data=DataBinding(HOSTED),
        mode=EMBEDDED,
        source=tmp_path,
        authors=("user:author@example.invalid",),
    )
    assert (folder / "application.umf.json").is_file()
    assert load(folder, archive, approval).data == DataBinding(HOSTED)


def test_jobs_without_a_service_principal_name_what_is_missing(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError) as refused:
        build(tmp_path, JOBS, identities(service=False))
    message = str(refused.value)
    assert "exactly one service principal" in message
    assert "found 0" in message
    assert "service-principal:" in message
    assert "run" in message
    assert "identityBindings" in message
