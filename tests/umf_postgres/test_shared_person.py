"""The shared person role of `umf.signed-identity/0.1` on the fabricated notebook (SD-035 slice 5).

Compiled by the released `umf-codegen`, installed and inspected by UMF's lifecycle on the test
cluster, and read through UMF's `SharedRolePolicy` by people nobody prepared. Batten's provider and
hosts are not involved."""

from __future__ import annotations

import json
import secrets
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.umf_postgres.local._deployment import compile_model
from pgsupport import PgServer
from psycopg import sql
from shared_person_model import CONFIGURATION, HOST_LOGIN, SCHEMA, model
from umf_access.lifecycle import apply_table_migration, inspect_table_history
from umf_access.lifecycle.catalog import CatalogError
from umf_access.lifecycle.identity_functions import FUNCTIONS, KEYS, write_identity_key
from umf_access.unified.session_sync import SyncSession
from umf_access.unified.shared_session import SharedRolePolicy
from umf_access.unified.signed_identity import IdentitySigner, IdentityStatement
from umf_codegen import compile_table_deployment

KEY_ID = "k1"
KEY = bytes(range(64, 96))
ROBIN = IdentityStatement("person", "workspace-user:1001")
SAGE = IdentityStatement("person", "invited:" + "a" * 32)
JOB = IdentityStatement("batch", "batch:notebook")
ROLES = (
    CONFIGURATION["ownerRole"],
    CONFIGURATION["personRole"],
    CONFIGURATION["batchRole"],
)
NOTE = sql.SQL("{}.note").format(sql.Identifier(SCHEMA))


def compiled(tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    source = tmp_path / "notebook.umf.json"
    source.write_text(json.dumps(model()))
    return compile_model(source, CONFIGURATION)


def test_the_notebook_compiles_on_the_shared_profile(tmp_path: Path) -> None:
    bundle, plan = compiled(tmp_path)
    assert bundle["configuration"]["identityProfile"] == "umf.signed-identity/0.1"
    identity = [s["sql"] for s in bundle["steps"] if s["kind"] == "identity"]
    assert identity[0].startswith(f'CREATE TABLE "{SCHEMA}".{KEYS} ')
    for function in FUNCTIONS:
        name = function.partition("(")[0]
        assert any(f'CREATE FUNCTION "{SCHEMA}".{name}(' in s for s in identity)
    assert plan["digest"]


def test_a_group_role_is_refused_on_the_shared_profile() -> None:
    editors: Any = {**CONFIGURATION, "groupRoles": {"editors": "notebook_editors"}}
    answer = compile_table_deployment(json.dumps(model()), configuration=editors)
    assert answer["status"] == "blocked"
    assert [d["path"] for d in answer["diagnostics"]] == ["/configuration/groupRoles"]


@dataclass
class Notebook:
    admin: psycopg.Connection[Any]
    host: str
    bundle: dict[str, Any]

    @contextmanager
    def as_owner(self) -> Generator[None]:
        with self.admin.transaction():
            self.admin.execute(
                sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(ROLES[0]))
            )
            self.admin.execute("SET LOCAL search_path=pg_catalog")
            yield

    def session(self) -> SyncSession:
        @contextmanager
        def connect(_identity: IdentityStatement) -> Generator[psycopg.Connection[Any]]:
            with psycopg.connect(self.host, autocommit=True) as db:
                yield db

        policy = SharedRolePolicy(
            person_role=CONFIGURATION["personRole"],
            batch_role=CONFIGURATION["batchRole"],
            schema=SCHEMA,
            signer=IdentitySigner(KEY_ID, KEY),
            host_login=HOST_LOGIN,
        )
        return SyncSession(connect, policy)


@pytest.fixture
def notebook(pg_server: PgServer, tmp_path: Path) -> Iterator[Notebook]:
    """The notebook installed on its own database, with the host's login and one key."""
    bundle, plan = compiled(tmp_path)
    database = f"notebook_{secrets.token_hex(6)}"
    pg_server.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
    try:
        with psycopg.connect(
            pg_server.conninfo("postgres", database), autocommit=True
        ) as admin:
            for role in ROLES:
                admin.execute(
                    sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role))
                )
            admin.execute(
                sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(HOST_LOGIN))
            )
            admin.execute(
                sql.SQL("GRANT {}, {} TO {} WITH SET TRUE, INHERIT FALSE").format(
                    *map(sql.Identifier, (*ROLES[1:], HOST_LOGIN))
                )
            )
            admin.execute(
                sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                    sql.Identifier(SCHEMA), sql.Identifier(ROLES[0])
                )
            )
            found = Notebook(admin, pg_server.conninfo(HOST_LOGIN, database), bundle)
            with found.as_owner():
                apply_table_migration(
                    admin,
                    plan,
                    approved_digest=plan["digest"],
                    expected_head=None,
                    person_roles=(),
                )
            with found.as_owner():
                write_identity_key(admin, SCHEMA, KEY_ID, KEY)
            yield found
    finally:
        pg_server.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(database)
            )
        )
        pg_server.execute(
            sql.SQL("DROP ROLE IF EXISTS {}").format(
                sql.SQL(", ").join(map(sql.Identifier, (HOST_LOGIN, *ROLES)))
            )
        )


def add_note(session: SyncSession, person: IdentityStatement, note_id: str) -> None:
    """`add_note`, with the owner parameter filled from the signed subject as the host does."""
    with session.open(person, read_only=False) as db:
        db.execute(
            sql.SQL("INSERT INTO {} VALUES (%s, %s, %s)").format(NOTE),
            (note_id, person.subject, "fabricated"),
        )


def listed(session: SyncSession, identity: IdentityStatement) -> list[str]:
    with session.open(identity) as db:
        query = sql.SQL("SELECT note_id FROM {} ORDER BY note_id").format(NOTE)
        return [row[0] for row in db.execute(query)]


@pytest.mark.integration
def test_install_creates_the_key_table_and_the_functions(notebook: Notebook) -> None:
    functions = notebook.admin.execute(
        "SELECT p.proname::text || '(' || pg_catalog.oidvectortypes(p.proargtypes) || ')'"
        " FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace"
        " WHERE n.nspname = %s ORDER BY 1",
        (SCHEMA,),
    ).fetchall()
    assert tuple(row[0] for row in functions) == FUNCTIONS
    keys = sql.SQL("SELECT key_id FROM {}.{}").format(
        sql.Identifier(SCHEMA), sql.Identifier(KEYS)
    )
    assert notebook.admin.execute(keys).fetchall() == [(KEY_ID,)]


@pytest.mark.integration
def test_inspection_passes(notebook: Notebook) -> None:
    with notebook.as_owner():
        found = inspect_table_history(notebook.admin, notebook.bundle, person_roles=())
    assert found["generation"] == 1


@pytest.mark.integration
def test_inspection_refuses_a_host_login_that_inherits_the_person_role(
    notebook: Notebook,
) -> None:
    notebook.admin.execute(
        sql.SQL("GRANT {} TO {} WITH INHERIT TRUE").format(
            sql.Identifier(CONFIGURATION["personRole"]), sql.Identifier(HOST_LOGIN)
        )
    )
    with (
        pytest.raises(CatalogError, match="identity-login-invalid"),
        notebook.as_owner(),
    ):
        inspect_table_history(notebook.admin, notebook.bundle, person_roles=())


@pytest.mark.integration
def test_two_signed_people_see_only_their_own_rows(notebook: Notebook) -> None:
    session = notebook.session()
    add_note(session, ROBIN, "r1")
    add_note(session, ROBIN, "r2")
    add_note(session, SAGE, "s1")
    assert listed(session, ROBIN) == ["r1", "r2"]
    assert listed(session, SAGE) == ["s1"]
    assert listed(session, JOB) == ["r1", "r2", "s1"]
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        session.open(SAGE, read_only=False) as db,
    ):
        db.execute(
            sql.SQL("INSERT INTO {} VALUES ('s2', %s, 'fabricated')").format(NOTE),
            (ROBIN.subject,),
        )


@pytest.mark.integration
def test_the_host_login_unsigned_sees_nothing_and_cannot_read_the_key(
    notebook: Notebook,
) -> None:
    add_note(notebook.session(), ROBIN, "r1")
    with psycopg.connect(notebook.host) as db:
        db.execute(
            sql.SQL("SET ROLE {}").format(sql.Identifier(CONFIGURATION["personRole"]))
        )
        assert (
            db.execute(sql.SQL("SELECT note_id FROM {}").format(NOTE)).fetchall() == []
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute(
                sql.SQL("SELECT * FROM {}.{}").format(
                    sql.Identifier(SCHEMA), sql.Identifier(KEYS)
                )
            )
