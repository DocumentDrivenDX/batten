"""Re-admission of a release that describes its records and fields (`COMMENT ON`)."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_store_readmit import FIELDS, NODE, ROW, release, run, snapshot
from test_store_readmit import old as old

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(NODE is None, reason="requires Node for the local worker"),
]


@pytest.mark.parametrize(
    "statement",
    [
        "COMMENT ON FUNCTION pg_catalog.now() IS 'clock'",
        "COMMENT ON SCHEMA app_data IS 'data'",
        "COMMENT ON TABLE batten_guard.receipts IS 'receipts'",
        "COMMENT ON TABLE batten_previous_data.sharing IS 'previous'",
        "COMMENT ON COLUMN batten_previous_data.sharing.id IS 'previous'",
        "COMMENT ON TABLE app_data.sharing IS 'a'; SELECT 1",
        "COMMENT ON TABLE app_data.sharing IS 'a' || current_user",
        "COMMENT ON TABLE app_data.sharing IS E'a\\'; SELECT 1",
    ],
)
def test_readmission_refuses_any_other_comment(
    tmp_path: Path, old: list[str], statement: str
) -> None:
    new, pins = release(tmp_path, "unsafe", FIELDS, statement)
    refused = run([*new, "--readmit", *pins])
    assert "unsupported PostgreSQL install statement" in refused.stderr
    assert snapshot(old) == [ROW]


def test_readmission_accepts_table_and_field_descriptions(
    tmp_path: Path, old: list[str]
) -> None:
    # The install compiler describes records and fields with COMMENT ON.
    new, pins = release(
        tmp_path,
        "described",
        FIELDS + ", note text",
        """COMMENT ON TABLE "app_data"."sharing" IS E'Who it''s shared with\\nand why'""",
        """COMMENT ON COLUMN "app_data"."sharing"."note" IS E'user:<email> or \\\\'""",
        "COMMENT ON COLUMN app_data.sharing.id IS 'plain ''text'''",
        "COMMENT ON COLUMN app_data.sharing.version IS NULL",
        record_fields=("id", "version", "note"),
    )
    admitted = run([*new, "--readmit", *pins])
    assert admitted.returncode == 0, admitted.stdout + admitted.stderr
    assert 'ALTER TABLE "app_data"."sharing" ADD COLUMN "note"' in admitted.stdout
    assert snapshot(new) == [{**ROW, "note": None}]
    same, pins = release(
        tmp_path,
        "redescribed",
        FIELDS + ", note text",
        "COMMENT ON TABLE app_data.sharing IS 'Shared rows'",
        record_fields=("id", "version", "note"),
    )
    assert snapshot([*same, "--readmit", *pins]) == [{**ROW, "note": None}]
