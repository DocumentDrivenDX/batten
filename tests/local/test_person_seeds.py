"""SD-042: a seed set is installed before any person id exists, so it cannot hold a person row."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest
from approval_desk.cli import application
from batten.hosting.local import LocalRuntime, LocalSettings

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
ASSETS = ROOT / "examples/approval-desk/web"


def seeded(tmp_path: Path, kind: str) -> LocalRuntime:
    model = json.loads(MODEL.read_text())
    tables = model["modules"][0]["extensions"]["umf.tables"]
    row = copy.deepcopy(tables["seedSets"][0]["rows"][0])
    for value in row["values"]:
        if value["field"]["element"] == "entitlement_subject_kind":
            value["value"] = {"string": kind}
    tables["seedSets"][0]["rows"].append(row)
    source = tmp_path / "seeded.umf.json"
    source.write_text(json.dumps(model))
    given = replace(application(MODEL, ASSETS), model=source)
    return LocalRuntime(
        given, LocalSettings(tmp_path / "data", 8833, 4, 60.0, 65536, 16, 600.0)
    )


async def test_a_seed_set_with_a_person_row_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="holds a person row of entitlements"):
        await seeded(tmp_path, "person").initialize()
    assert not (tmp_path / "data").exists()
