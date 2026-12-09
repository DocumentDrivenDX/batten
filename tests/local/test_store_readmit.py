"""Re-admitting a new prepared release on an existing local store (`batten run --readmit`)."""

from __future__ import annotations

from pathlib import Path

import pytest
from batten.umf_postgres.local.prepared import readmit, tables_digest

TABLES = ["CREATE TABLE app_data.entry (id text PRIMARY KEY)"]


def store(tmp_path: Path, *, tables: list[str] | None = TABLES) -> Path:
    data = tmp_path / "store"
    data.mkdir()
    (data / "prepared.sha256").write_text("old-digest")
    if tables is not None:
        (data / "tables.sha256").write_text(tables_digest(tables))
    return data


def test_a_release_with_the_same_tables_is_admitted_and_keeps_the_store(
    tmp_path: Path,
) -> None:
    data = store(tmp_path)
    (data / "pgdata").mkdir()
    readmit(data, "new-digest", list(TABLES))
    assert (data / "prepared.sha256").read_text() == "new-digest"
    assert (data / "pgdata").is_dir()
    assert not (data / "prepared.sha256.new").exists()


def test_a_release_that_changes_the_tables_is_refused(tmp_path: Path) -> None:
    data = store(tmp_path)
    with pytest.raises(ValueError, match="changes the tables"):
        readmit(data, "new-digest", [*TABLES, "CREATE TABLE app_data.other ()"])
    assert (data / "prepared.sha256").read_text() == "old-digest"


def test_a_store_without_a_table_digest_is_refused(tmp_path: Path) -> None:
    data = store(tmp_path, tables=None)
    with pytest.raises(ValueError, match="records no table digest"):
        readmit(data, "new-digest", list(TABLES))
    assert (data / "prepared.sha256").read_text() == "old-digest"


def test_an_uninitialized_store_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="initialization required"):
        readmit(tmp_path, "new-digest", list(TABLES))
    assert not (tmp_path / "prepared.sha256").exists()


def test_the_table_digest_depends_on_every_statement_and_its_order() -> None:
    a, b = "CREATE TABLE a ()", "CREATE TABLE b ()"
    assert tables_digest([a, b]) == tables_digest([a, b])
    assert tables_digest([a, b]) != tables_digest([b, a])
    assert tables_digest([a]) != tables_digest([a, b])
