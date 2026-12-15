"""The approval model compiles with the released umf-codegen, without a database."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from approval_desk.cli import application
from batten.umf_postgres.local._deployment import compile_model, raw_binding
from row_rule_model import (
    ALLOW,
    CONFIGURATION,
    MODULE,
    ON_READABLE_DOCUMENT,
    READABLE,
    model,
    ref,
)

MODEL = (
    Path(__file__).resolve().parents[2]
    / "examples/approval-desk/model/approval.umf.json"
)


def configuration(tmp_path: Path) -> dict[str, object]:
    return dict(application(MODEL, tmp_path).database)


def test_approval_model_compiles_to_a_bundle_and_an_initial_plan(
    tmp_path: Path,
) -> None:
    bundle, plan = compile_model(MODEL, configuration(tmp_path))
    assert bundle["configuration"]["schema"] == "approval_app"
    assert bundle["sourceDigest"] and bundle["bundleDigest"]
    assert plan["digest"]


def test_raw_binding_describes_the_desk_tables(tmp_path: Path) -> None:
    bundle, _plan = compile_model(MODEL, configuration(tmp_path))
    binding = raw_binding(bundle)
    assert binding["schema"] == "approval_app"
    assert binding["modelSha256"] == bundle["sourceDigest"]
    assert [t["native"] for t in binding["tables"]] == ["requests", "entitlements"]
    assert all(table["key"] and table["columns"] for table in binding["tables"])


def test_an_invalid_model_is_refused(tmp_path: Path) -> None:
    broken = tmp_path / "broken.umf.json"
    broken.write_text('{"modules": []}')
    with pytest.raises(ValueError, match="refused"):
        compile_model(broken, configuration(tmp_path))


def library(tmp_path: Path, document: dict[str, object]) -> Path:
    path = tmp_path / "library.umf.json"
    path.write_text(json.dumps(document))
    return path


def test_raw_binding_describes_every_table(tmp_path: Path) -> None:
    bundle, _plan = compile_model(library(tmp_path, model()), CONFIGURATION)
    tables = raw_binding(bundle)["tables"]
    assert [(t["native"], t["key"]) for t in tables] == [
        ("document", ["doc_id"]),
        ("access", ["acc_document", "acc_role"]),
        ("note", ["note_id"]),
    ]


def test_a_json_field_is_refused_before_anything_is_installed(tmp_path: Path) -> None:
    """UMF stores `jsonb`, but the pinned table operations have no carrier for it."""
    bundle, _plan = compile_model(
        library(tmp_path, model(detail="json")), CONFIGURATION
    )
    with pytest.raises(ValueError, match="cannot carry json field doc_detail"):
        raw_binding(bundle)


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param({"kind": "not", "rule": READABLE}, id="negation"),
        pytest.param({"kind": "owner", "field": ref("doc_detail")}, id="inside-json"),
        pytest.param(
            {
                **ON_READABLE_DOCUMENT,
                "path": [{"module": MODULE, "id": "absent", "direction": "forward"}],
            },
            id="via-without-a-foreign-key",
        ),
        pytest.param(
            {
                "kind": "related",
                "record": ref("Note"),
                "matches": [{"source": ref("doc_id"), "target": ref("note_document")}],
                "rule": ALLOW,
            },
            id="cycle",
        ),
    ],
)
def test_a_row_rule_umf_cannot_enforce_is_refused(
    tmp_path: Path, rule: dict[str, object]
) -> None:
    with pytest.raises(ValueError, match="refused"):
        compile_model(library(tmp_path, model(rule, detail="json")), CONFIGURATION)
