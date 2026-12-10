"""Admission limits on D1 capability pins and command input codecs."""

import sqlite3
from contextlib import closing

import pytest
from batten.d1 import D1BatchAdapter, D1Route, GeneratedD1Execution
from batten.d1.writes import _table

from .test_d1_host import Primary, prepared_artifacts


def execution(pins: dict[str, str] | None = None) -> GeneratedD1Execution:
    read, _ = prepared_artifacts()
    with closing(sqlite3.connect(":memory:")) as db:
        return GeneratedD1Execution(
            D1BatchAdapter(Primary(db)),
            read,
            {"notes": D1Route("Note", "primary")},
            cursor_secret=bytes(range(32)),
            capability_pins=pins,
        )


def test_partial_pins_merge_over_the_defaults() -> None:
    defaults = dict(execution().capabilities())
    pinned = dict(execution({"read.profile": defaults["read.profile"]}).capabilities())
    assert pinned == defaults
    assert {"source.digest", "artifact.digest"} <= set(pinned)


def test_extra_pins_are_kept_and_differing_defaults_are_refused() -> None:
    kept = execution({"binding.profile": "d1/1"}).capabilities()
    assert kept["binding.profile"] == "d1/1"
    assert "source.digest" in kept
    with pytest.raises(ValueError, match="pins differ"):
        execution({"source.digest": "0" * 64})
    with pytest.raises(ValueError, match="named strings"):
        execution({"": "x"})


def test_command_inputs_over_non_string_codecs_are_refused_at_admission() -> None:
    command = {
        "key": "id",
        "command": "c",
        "update": "UPDATE t SET a = ?",
        "fields": {},
    }
    for codec in ("boolean", "decimal2"):
        table = {**command, "fields": {"flag": codec}}
        with pytest.raises(ValueError, match="string tokens only"):
            _table(table, "id", {"flag": codec})
    assert _table(
        {**command, "fields": {"payload": "string"}}, "id", {"payload": "string"}
    )
