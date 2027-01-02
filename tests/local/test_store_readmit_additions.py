"""Re-admission that adds tables, links and choices to a store with rows in it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_store_readmit import FIELDS, ROW, operation, release, run, snapshot

pytestmark = pytest.mark.integration

PLACES = ("CREATE TABLE app_data.team (id text PRIMARY KEY, name text NOT NULL)",)
TEAM_GRANTS = (
    "GRANT SELECT, INSERT ON app_data.team TO batten_guard_runner",
    "GRANT INSERT ON app_data.sharing TO batten_guard_runner",
)
STATUS = "status text, CONSTRAINT sharing_status CHECK (status IN ({}))"


def records(args: list[str]) -> dict[str, list[dict[str, object]]]:
    result = run(args)
    assert result.returncode == 0, result.stdout + result.stderr
    found = json.loads(result.stdout.splitlines()[-1])["result"]
    return {"sharing": found["rows"], **found["records"]}


def add(args: list[str], record: str, key: str, **values: object) -> dict[str, object]:
    call = operation(args, "add", json.dumps({"record": record, "values": values}))
    call[call.index("--key") + 1] = key * 32
    return json.loads(run(call).stdout)


def linked(root: Path, name: str) -> tuple[list[str], list[str]]:
    return release(
        root,
        name,
        FIELDS + ", team text",
        *PLACES,
        "CREATE TABLE app_data.member (id text PRIMARY KEY, team text NOT NULL,"
        " sharing text REFERENCES app_data.sharing (id))",
        "ALTER TABLE app_data.member ADD CONSTRAINT member_team"
        " FOREIGN KEY (team) REFERENCES app_data.team (id) DEFERRABLE INITIALLY DEFERRED",
        "ALTER TABLE app_data.sharing ADD CONSTRAINT sharing_team"
        " FOREIGN KEY (team) REFERENCES app_data.team (id)",
        "GRANT SELECT, INSERT ON app_data.member TO batten_guard_runner",
        *TEAM_GRANTS,
        record_fields=("id", "version", "team"),
        more={"team": ("id", "name"), "member": ("id", "team", "sharing")},
    )


def test_new_tables_and_a_link_to_one_keep_the_rows(tmp_path: Path) -> None:
    grants = "GRANT INSERT ON app_data.sharing TO batten_guard_runner"
    old, pins = release(tmp_path, "old", FIELDS, grants)
    assert snapshot([*old, "--init", *pins]) == [ROW]
    new, pins = linked(tmp_path, "new")
    changed = run([*new, "--readmit", *pins])
    assert changed.returncode == 0, changed.stdout + changed.stderr
    assert "CREATE TABLE app_data.team" in changed.stdout
    kept = {**ROW, "team": None}
    assert records(new) == {"sharing": [kept], "team": [], "member": []}

    assert add(new, "team", "b", id="t", name="Team")["status"] == "succeeded"
    assert (
        add(new, "sharing", "c", id="s", version=1, team="t")["status"] == "succeeded"
    )
    assert (
        add(new, "member", "d", id="m", team="t", sharing="s")["status"] == "succeeded"
    )
    for key, values in {
        "e": {"id": "n", "team": "none", "sharing": None},
        "f": {"id": "n", "team": "t", "sharing": "none"},
    }.items():
        assert add(new, "member", key, **values)["status"] != "succeeded"
    assert (
        add(new, "sharing", "0", id="u", version=1, team="none")["status"]
        != "succeeded"
    )
    after = records(new)
    assert [len(rows) for rows in after.values()] == [2, 1, 1]
    assert kept in after["sharing"]

    same, pins = linked(tmp_path, "same")
    unchanged = run([*same, "--readmit", *pins])
    assert "tables unchanged" in unchanged.stdout, unchanged.stderr
    assert records(same) == after


def test_a_choice_field_can_be_added_and_given_more_choices(tmp_path: Path) -> None:
    grant = "GRANT INSERT ON app_data.sharing TO batten_guard_runner"
    old, pins = release(tmp_path, "old", FIELDS, grant)
    assert snapshot([*old, "--init", *pins]) == [ROW]
    listed = ("'open'", "'open', 'it''s, done'", "'open', 'it''s, done', 'late'")
    names = ("id", "version", "status")
    for number, values in enumerate(listed):
        new, pins = release(
            tmp_path,
            f"build{number}",
            f"{FIELDS}, {STATUS.format(values)}",
            grant,
            record_fields=names,
        )
        changed = run([*new, "--readmit", *pins])
        assert changed.returncode == 0, changed.stdout + changed.stderr
        old = new
    assert (
        add(old, "sharing", "b", id="b", version=1, status="it's, done")["status"]
        == "succeeded"
    )
    assert (
        add(old, "sharing", "c", id="c", version=1, status="other")["status"]
        != "succeeded"
    )
    before = snapshot(old)
    for name, values in {"fewer": "'open', 'late'", "other": "'open', 'new'"}.items():
        new, pins = release(
            tmp_path,
            name,
            f"{FIELDS}, {STATUS.format(values)}",
            grant,
            record_fields=names,
        )
        refused = run([*new, "--readmit", *pins])
        assert refused.returncode == 1
        assert "sharing.status: key or constraint changed" in refused.stderr
    assert snapshot(old) == before


@pytest.mark.parametrize(
    ("statements", "diagnostic"),
    [
        (("GRANT SELECT ON app_data.team TO PUBLIC",), "team: unsupported new grant"),
        (
            ("ALTER TABLE app_data.sharing ENABLE ROW LEVEL SECURITY",),
            "sharing: table access or index rules changed",
        ),
        (
            ("CREATE INDEX extra ON app_data.sharing (version)",),
            "sharing: table access or index rules changed",
        ),
    ],
)
def test_a_new_table_brings_no_other_change(
    tmp_path: Path, statements: tuple[str, ...], diagnostic: str
) -> None:
    old, pins = release(tmp_path, "old", FIELDS)
    assert snapshot([*old, "--init", *pins]) == [ROW]
    new, pins = release(tmp_path, "new", FIELDS, *PLACES, *statements)
    refused = run([*new, "--readmit", *pins])
    assert refused.returncode == 1 and diagnostic in refused.stderr, refused.stderr
    assert snapshot(old) == [ROW]


def test_a_table_cannot_be_removed(tmp_path: Path) -> None:
    old, pins = release(tmp_path, "old", FIELDS, *PLACES)
    assert snapshot([*old, "--init", *pins]) == [ROW]
    new, pins = release(tmp_path, "new", FIELDS)
    refused = run([*new, "--readmit", *pins])
    assert "team: table was removed or renamed" in refused.stderr
    assert snapshot(old) == [ROW]


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE batten_previous_data.sharing SET version = 999",
        "DELETE FROM batten_previous_data.sharing",
        "DELETE FROM batten_guard.receipts",
        "GRANT ALL ON batten_guard.receipts TO PUBLIC",
        "COMMIT; SELECT 1/0",
        "CREATE TABLE app_data.extra (id text); SELECT 1",
        "CREATE TABLE app_data.stashed AS SELECT * FROM batten_previous_data.sharing",
        "CREATE TABLE app_data.stashed (id) AS SELECT (1) WHERE FALSE",
    ],
)
def test_readmission_refuses_statements_outside_install_ddl(
    tmp_path: Path, statement: str
) -> None:
    old, pins = release(tmp_path, "old", FIELDS)
    assert snapshot([*old, "--init", *pins]) == [ROW]
    new, pins = release(tmp_path, "new", FIELDS + ", note text", statement)
    result = run([*new, "--readmit", *pins])
    assert result.returncode == 1 and "install statement" in result.stderr
    assert snapshot(old) == [ROW]
