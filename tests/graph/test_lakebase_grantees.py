"""Tolerating Lakebase's platform grantees in a Truss install: off by default, never free text.

The unit tests use a stand-in for Truss's installer and assert what is passed to it. The native
test reproduces the shape of Lakebase's event triggers on PostgreSQL and runs the real install."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest
from batten.graph import parse_graph
from batten.truss import _provision
from batten.truss._lakebase import lakebase_grantees
from psycopg import sql
from test_graph import GRAPH

SPEC = parse_graph(GRAPH)
OID = 16408
FOUR = (
    "databricks_gateway",
    "databricks_reader_16408",
    "databricks_superuser",
    "databricks_writer_16408",
)


class Rows:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def __iter__(self) -> Any:
        return iter(self.rows)


class Connection:
    """The connection `provision_graph` opens first: it answers the two catalog queries."""

    def __init__(self, roles: tuple[str, ...]) -> None:
        self.roles = roles
        self.closed = False

    def execute(self, query: str, params: Any = None) -> Rows:
        if "pg_database" in query:
            return Rows([(OID,)])
        if "pg_roles" in query:
            return Rows([(r,) for r in params[0] if r in self.roles])
        return Rows([])

    def commit(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class Refused:
    code = "third_party_grant"
    role_name = "databricks_gateway"
    object_class = "schema"
    phase = "pre_ownership"


class Assembly:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def install_in_transaction(self, tx: object, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return type("Outcome", (), {"value": Refused()})()


def stand_in(monkeypatch: pytest.MonkeyPatch, roles: tuple[str, ...]) -> Assembly:
    pytest.importorskip("truss")
    assembly = Assembly()
    host = type("Host", (), {"detach": lambda self: None})()
    monkeypatch.setattr(_provision, "_open", lambda connect: Connection(roles))
    monkeypatch.setattr(_provision, "_assembly", lambda c: (host, assembly, None))
    return assembly


def provision(**kwargs: Any) -> Any:
    def refuse() -> Any:
        raise AssertionError("not reached")

    return _provision.provision_graph(
        SPEC, admin=refuse, login=refuse, login_role="app", **kwargs
    )


def test_by_default_nothing_is_tolerated_and_the_refusal_names_the_setting(
    monkeypatch: pytest.MonkeyPatch,
):
    assembly = stand_in(monkeypatch, FOUR)
    with pytest.raises(
        ValueError, match="tolerate_lakebase_platform_grantees"
    ) as caught:
        provision()
    assert assembly.calls == [{"tolerated_grantees": ()}]
    text = str(caught.value)
    assert "role_name=databricks_gateway" in text and "off by default" in text
    for what in ("read every Truss table", "create objects", "grant option"):
        assert what in text


def test_the_setting_passes_exactly_the_four_roles_of_this_database(
    monkeypatch: pytest.MonkeyPatch,
):
    assembly = stand_in(monkeypatch, FOUR)
    with pytest.raises(ValueError) as caught:  # the stand-in still refuses
        provision(tolerate_lakebase_platform_grantees=True)
    assert assembly.calls == [{"tolerated_grantees": FOUR}]
    assert "tolerate_lakebase_platform_grantees" not in str(caught.value)


def test_the_setting_refuses_where_a_platform_role_is_missing(
    monkeypatch: pytest.MonkeyPatch,
):
    assembly = stand_in(monkeypatch, FOUR[:3])  # no writer: not this Lakebase database
    with pytest.raises(ValueError, match="databricks_writer_16408"):
        provision(tolerate_lakebase_platform_grantees=True)
    assert assembly.calls == []  # Truss was never asked


def test_a_second_provision_is_refused_in_words_that_say_so():
    refused = type("InstallRefused", (), {"code": "already_installed"})()
    text = _provision._refusal(refused)
    assert "already_installed" in text and "one-time operator step" in text


def test_the_roles_are_derived_from_the_database_not_given():
    connection = Connection(("databricks_gateway", "databricks_superuser"))
    with pytest.raises(ValueError, match="do not exist here"):
        lakebase_grantees(connection)
    assert lakebase_grantees(Connection(FOUR)) == FOUR
    with pytest.raises(TypeError):
        provision(tolerate_lakebase_platform_grantees=True, tolerated_grantees=("x",))


TRIGGER = """
CREATE FUNCTION public.grant_on_new_objects() RETURNS event_trigger LANGUAGE plpgsql AS $$
DECLARE c record; r text;
BEGIN
  FOR c IN SELECT * FROM pg_event_trigger_ddl_commands() LOOP
    FOR r IN SELECT name FROM public.platform_roles LOOP
      IF c.command_tag = 'CREATE SCHEMA' THEN
        EXECUTE format('GRANT USAGE ON SCHEMA %s TO %I', c.object_identity, r);
      ELSIF c.command_tag = 'CREATE TABLE' THEN
        EXECUTE format('GRANT SELECT ON TABLE %s TO %I', c.object_identity, r);
      ELSIF c.command_tag = 'CREATE SEQUENCE' THEN
        EXECUTE format('GRANT ALL ON SEQUENCE %s TO %I', c.object_identity, r);
      END IF;
    END LOOP;
  END LOOP;
END $$;
CREATE EVENT TRIGGER grant_on_new_objects ON ddl_command_end
  WHEN TAG IN ('CREATE SCHEMA', 'CREATE TABLE', 'CREATE SEQUENCE')
  EXECUTE FUNCTION public.grant_on_new_objects();
"""


@pytest.fixture
def lakebase_shaped(request: pytest.FixtureRequest) -> Any:
    """A database whose new schemas, tables and sequences are granted to the platform roles by
    an event trigger, as Lakebase's three are; `extra` roles are granted too."""
    pytest.importorskip("truss.graph")
    server = request.getfixturevalue("pg_server")
    database = request.getfixturevalue("new_database")(False)
    created: list[str] = []

    def make(extra: tuple[str, ...] = ()) -> tuple[Any, Any, tuple[str, ...]]:
        with psycopg.connect(
            server.conninfo("postgres", database), autocommit=True
        ) as db:
            row = db.execute(
                "SELECT oid FROM pg_database WHERE datname = current_database()"
            ).fetchone()
            assert row is not None
            oid = row[0]
            names = (
                "databricks_gateway",
                "databricks_superuser",
                f"databricks_reader_{oid}",
                f"databricks_writer_{oid}",
            )
            for role in (*names, *extra):
                db.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
                created.append(role)
            granted = [*names, *extra]
            db.execute("CREATE TABLE public.platform_roles (name text)")
            for role in granted:
                db.execute("INSERT INTO public.platform_roles VALUES (%s)", [role])
            db.execute(TRIGGER)

        def admin() -> Any:
            return psycopg.connect(server.conninfo("postgres", database))

        def login() -> Any:
            from pgsupport import LOGIN

            return psycopg.connect(server.conninfo(LOGIN, database))

        return admin, login, names

    yield make
    with psycopg.connect(server.conninfo("postgres", database), autocommit=True) as db:
        db.execute("DROP EVENT TRIGGER IF EXISTS grant_on_new_objects")
        for role in created:
            db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
    for role in created:
        server.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def run(admin: Any, login: Any, **kwargs: Any) -> Any:
    from pgsupport import LOGIN

    # A thread of its own: Truss runs a JavaScript engine that refuses a running loop.
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(
            _provision.provision_graph,
            SPEC,
            admin=admin,
            login=login,
            login_role=LOGIN,
            **kwargs,
        ).result()


@pytest.mark.integration
def test_without_the_setting_truss_refuses_the_platform_grants(lakebase_shaped):
    admin, login, _ = lakebase_shaped()
    with pytest.raises(ValueError, match="third_party_grant") as caught:
        run(admin, login)
    assert "tolerate_lakebase_platform_grantees" in str(caught.value)


@pytest.mark.integration
def test_with_the_setting_the_install_goes_through_and_records_the_roles(
    lakebase_shaped, caplog
):
    admin, login, names = lakebase_shaped()
    caplog.set_level("WARNING", logger="batten.truss")
    installed = run(admin, login, tolerate_lakebase_platform_grantees=True)
    assert installed.tolerated_grantees == tuple(sorted(names))
    assert installed.installation_id and installed.reason
    assert any("databricks_gateway" in r.getMessage() for r in caplog.records)


@pytest.mark.integration
def test_with_the_setting_truss_still_refuses_any_other_grantee(lakebase_shaped):
    admin, login, _ = lakebase_shaped(extra=("some_other_role",))
    with pytest.raises(ValueError, match="third_party_grant") as caught:
        run(admin, login, tolerate_lakebase_platform_grantees=True)
    assert "some_other_role" in str(caught.value)
