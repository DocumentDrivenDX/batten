"""`related`, `via` and `jsonb` row rules as the backstop for exclusions (CONTRACT-035 rule 6).

Every read and write goes through `TablePort` as a person, so nothing here relies on
`Host.invoke`: what a person cannot see is decided by PostgreSQL alone."""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncGenerator, Mapping
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.umf_postgres.local._deployment import compile_model
from batten.umf_postgres.local.provision import provision_table_roles
from hosted_fixtures import lakebase_fake
from psycopg import sql
from psycopg.conninfo import make_conninfo
from row_rule_library import DETAIL, MEMBERSHIPS, PEOPLE, Library, open_library, seed
from row_rule_model import CONFIGURATION, model
from umf_access.lifecycle import apply_table_migration

pytestmark = pytest.mark.integration


@pytest.fixture(params=["local", "hosted-fake"])
async def library(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncGenerator[Library, None]:
    hosted = request.param != "local"
    fake = request.getfixturevalue("lakebase_fake") if hosted else None
    async with open_library(tmp_path, fake) as found:
        yield found


async def read(library: Library, person: str) -> tuple[list[str], list[str]]:
    return (
        await library.listed(person, "document", "doc_id"),
        await library.listed(person, "note", "note_id"),
    )


async def retitle(library: Library, person: str, title: str, key: str) -> Any:
    return await library.run(
        person, "retitle_document", key=key, doc_id="plan", doc_title=title
    )


async def add_note(
    library: Library, person: str, key: str, document: str = "plan"
) -> Any:
    return await library.run(
        person, "add_note", key=key, note_id=key, note_document=document, note_body="x"
    )


def affected(answer: Mapping[str, Any]) -> str:
    (item,) = answer["table"]["result"]["items"]
    return item["affectedCount"]["integerToken"]


async def test_a_person_reads_only_what_the_access_record_names(
    library: Library,
) -> None:
    """`related` guards the documents and `via` their notes, for lists and key lookups.
    Each case pays for a new database, so the people and the probes share one."""
    for person, documents in (
        ("alex", ["guide", "plan"]),  # permitted
        ("blake", ["guide"]),  # excluded from `plan`
        ("casey", []),  # never granted
    ):
        assert await read(library, person) == (
            documents,
            [f"on-{document}" for document in documents],
        )
        assert await library.listed(person, "access", "acc_document") == documents
        found = await library.run(person, "get_document", doc_id="plan")
        assert len(found["table"]["rows"]) == ("plan" in documents)
    hidden = await library.run("blake", "get_document", doc_id="plan")
    assert hidden == await library.run("blake", "get_document", doc_id="none")


async def test_an_excluded_person_changes_nothing(library: Library) -> None:
    """An update that meets no visible row is `applied` with a count of 0, so a caller must
    read the count; an insert under a hidden document is denied."""
    assert affected(await retitle(library, "blake", "Taken", "k-1")) == "0"
    hidden = await add_note(library, "blake", "k-2")
    assert hidden["error"] == {"code": "DENIED"}
    assert hidden == await add_note(library, "blake", "k-5", document="none")
    # Nobody writes the access record as a person, whoever lets them call the command.
    inputs = {"acc_document": "plan", "acc_role": PEOPLE["blake"]}
    granted = await library.run("blake", "grant_access", key="k-6", **inputs)
    assert granted["error"] == {"code": "DENIED"}
    assert affected(await retitle(library, "alex", "Renamed", "k-3")) == "1"
    assert affected(await add_note(library, "alex", "k-4")) == "1"
    with library.batch() as db:
        assert db.execute(
            "SELECT doc_title FROM library_app.document WHERE doc_id = 'plan'"
        ).fetchall() == [("Renamed",)]
        assert db.execute(
            "SELECT note_id FROM library_app.note WHERE note_document = 'plan' ORDER BY 1"
        ).fetchall() == [("k-4",), ("on-plan",)]


async def test_an_exclusion_takes_effect_at_the_next_call(library: Library) -> None:
    with library.batch() as db:
        db.execute(
            "DELETE FROM library_app.access WHERE acc_document = 'plan' AND acc_role = %s",
            (PEOPLE["alex"],),
        )
    assert await read(library, "alex") == (["guide"], ["on-guide"])
    with library.batch() as db:
        db.execute(
            "INSERT INTO library_app.access VALUES ('plan', %s)", (PEOPLE["alex"],)
        )
    assert await read(library, "alex") == (["guide", "plan"], ["on-guide", "on-plan"])
    # The record names people. A group row would otherwise readmit an excluded member.
    with library.batch() as db:
        db.execute("INSERT INTO library_app.access VALUES ('plan', 'library_editors')")
    assert await read(library, "blake") == (["guide"], ["on-guide"])


def test_rows_holding_jsonb_are_guarded_natively(
    pg_server: Any, tmp_path: Path
) -> None:
    """The pinned table operations cannot carry `jsonb` (see `test_compile.py`), so this
    installs UMF's own plan and reads as each person's role."""
    source = tmp_path / "library.umf.json"
    source.write_text(json.dumps(model(detail="json")))
    _bundle, plan = compile_model(source, CONFIGURATION)
    name = f"row_rules_{secrets.token_hex(4)}"
    with psycopg.connect(pg_server.admin, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    uri = make_conninfo(pg_server.admin, dbname=name)
    with psycopg.connect(uri, autocommit=True) as admin:
        provision_table_roles(admin, CONFIGURATION, PEOPLE, MEMBERSHIPS)
        with admin.transaction():
            admin.execute("SET LOCAL ROLE library_owner")
            admin.execute("SET LOCAL search_path=pg_catalog")
            apply_table_migration(
                admin,
                plan,
                approved_digest=plan["digest"],
                expected_head=None,
                person_roles=tuple(PEOPLE.values()),
            )
        seed(uri)
        seen = {}
        for person, role in PEOPLE.items():
            with admin.transaction():
                admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
                seen[person] = admin.execute(
                    "SELECT doc_id, doc_detail FROM library_app.document ORDER BY 1"
                ).fetchall()
                inside = admin.execute(
                    "SELECT count(*) FROM library_app.document"
                    ' WHERE doc_detail @> \'{"tags": ["blue"]}\''
                ).fetchone()
                assert inside == (len(seen[person]),)
    assert seen == {
        "alex": [("guide", DETAIL), ("plan", DETAIL)],
        "blake": [("guide", DETAIL)],
        "casey": [],
    }


__all__ = ["lakebase_fake"]
