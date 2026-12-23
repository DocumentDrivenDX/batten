"""pgvector and UMF tables in one database. PostgreSQL lets PUBLIC execute an extension's
functions, and UMF then refuses to install; the stores migration takes that right away when the
provisioning login owns the functions. On Lakebase the platform owns them, and the operator can
accept that for one extension by name."""

from __future__ import annotations

import logging
from collections.abc import Generator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks import __main__ as command
from batten.hosting.databricks._relational import HOSTED, DataBinding
from batten.hosting.databricks._stores import provision_stores, store_family
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.postgres import Component, _extensions, migrate
from batten.postgres.vector import PostgresVectorStore
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local.tables import install_tables
from batten.vector import CollectionSpec, Item
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from pgsupport import q
from table_deployment import MEMBERSHIPS, MODEL, PEOPLE
from test_served_tables import CONFIGURATION
from umf_access.lifecycle.catalog import CatalogError

pytestmark = pytest.mark.integration

OPEN = (
    "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
    " WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'"
    " AND has_function_privilege('public', p.oid, 'EXECUTE')"
)


def deployment(data: DataBinding, schema: str = "batten_store") -> Any:
    return SimpleNamespace(
        stores=StoresPlan(schema, ("vector",)),
        data=data,
        artifact=SimpleNamespace(id="example.app"),
    )


def superuser(fake: LakebaseFake, database: str) -> str:
    return fake.admin + f" dbname={database}"


def install(fake: LakebaseFake, database: str) -> None:
    with psycopg.connect(fake.provisioning_dsn(database), autocommit=True) as db:
        install_tables(db, MODEL, CONFIGURATION, PEOPLE, MEMBERSHIPS, APP)


def open_functions(fake: LakebaseFake, database: str) -> int:
    with psycopg.connect(superuser(fake, database)) as db:
        row = db.execute(OPEN).fetchone()
    assert row is not None
    return row[0]


async def test_tables_install_beside_pgvector_once_its_functions_are_closed(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        admin, target = superuser(lakebase_fake, name), deployment(DataBinding(HOSTED))
        with psycopg.connect(admin, autocommit=True) as db:
            db.execute("CREATE EXTENSION vector")
            assert open_functions(lakebase_fake, name) > 100
            await provision_stores(target, admin, [APP])
            assert open_functions(lakebase_fake, name) == 0
            # A second stores schema finds them closed and still gets its own grant.
            other = deployment(DataBinding(HOSTED), "batten_other")
            await provision_stores(other, admin, [APP])
            may = "has_function_privilege('batten_other_runtime', 'vector_dims(vector)', 'EXECUTE')"
            assert db.execute(q(f"SELECT {may}")).fetchone() == (True,)
            # An extension update can add a function that PUBLIC may execute.
            db.execute("GRANT EXECUTE ON FUNCTION vector_dims(vector) TO PUBLIC")
        with pytest.raises(CatalogError, match="external-authority-present"):
            install(lakebase_fake, name)
        await provision_stores(target, admin, [APP])
        assert open_functions(lakebase_fake, name) == 0
    with lakebase_fake.database() as name:
        admin = superuser(lakebase_fake, name)
        await provision_stores(target, admin, [APP])
        install(lakebase_fake, name)
        credentials = lakebase_fake.credentials()
        hosted = HostedConnection(
            lakebase_fake.conninfo(name, APP), credentials.password_sync
        )
        async with store_family(
            target, hosted.conninfo, hosted.async_password
        ) as family:
            assert family is not None
            store = PostgresVectorStore(family.source, family.scope)
            spec = CollectionSpec("notes", 2, "cosine")
            await store.upsert(spec, [Item("one", [1.0, 0.0], ["ana"], {})], "ana")
            found = await store.query(spec, (1.0, 0.0), 5, {}, "ana")
            assert [match.id for match in found] == ["one"]


async def test_functions_of_another_owner_are_refused_or_reported(
    lakebase_fake: LakebaseFake, caplog: pytest.LogCaptureFixture
) -> None:
    with lakebase_fake.database() as name:
        with psycopg.connect(superuser(lakebase_fake, name), autocommit=True) as db:
            db.execute("CREATE EXTENSION vector")
            db.execute("GRANT ALL ON SCHEMA public TO batten_provisioner")
        admin = HostedConnection(lakebase_fake.provisioning_dsn(name))
        with pytest.raises(ValueError, match="extension functions not owned: vector"):
            await provision_stores(deployment(DataBinding(HOSTED)), admin, [APP])
        with caplog.at_level(logging.WARNING, "batten.postgres"):
            await provision_stores(deployment(DataBinding()), admin, [APP])
        assert "UMF tables cannot be installed" in caplog.text


@contextmanager
def platform_database(fake: LakebaseFake) -> Generator[tuple[str, HostedConnection]]:
    """A database where another role than the provisioning login owns pgvector's functions,
    and one event trigger function of the platform is open too, as on Lakebase."""
    with fake.database() as name:
        with psycopg.connect(superuser(fake, name), autocommit=True) as db:
            db.execute("CREATE EXTENSION vector")
            db.execute("GRANT ALL ON SCHEMA public TO batten_provisioner")
            db.execute(
                "CREATE FUNCTION public.platform_hook() RETURNS event_trigger"
                " LANGUAGE plpgsql AS 'BEGIN NULL; END'"
            )
        yield name, HostedConnection(fake.provisioning_dsn(name))


async def test_the_operator_accepts_the_functions_of_one_named_extension(
    lakebase_fake: LakebaseFake, caplog: pytest.LogCaptureFixture
) -> None:
    target = deployment(DataBinding(HOSTED))
    with platform_database(lakebase_fake) as (name, admin):
        before = open_functions(lakebase_fake, name)
        # Twice: a later run needs the option again and then changes nothing.
        for _ in range(2):
            await provision_stores(target, admin, [APP], platform_extensions=["vector"])
        assert open_functions(lakebase_fake, name) == before
        with pytest.raises(ValueError, match="extension functions not owned: vector"):
            await provision_stores(target, admin, [APP])
        hosted = HostedConnection(
            lakebase_fake.conninfo(name, APP), lakebase_fake.credentials().password_sync
        )
        with caplog.at_level(logging.WARNING, "batten.postgres"):
            async with store_family(
                target, hosted.conninfo, hosted.async_password
            ) as family:
                assert family is not None
                store = PostgresVectorStore(family.source, family.scope)
                spec = CollectionSpec("notes", 2, "cosine")
                await store.upsert(spec, [Item("one", [1.0, 0.0], ["ana"], {})], "ana")
                found = await store.query(spec, (1.0, 0.0), 5, {}, "ana")
                assert [match.id for match in found] == ["one"]
        assert "can execute the functions of extension vector" in caplog.text
        # An extension update can add an open function. It belongs to the extension.
        with psycopg.connect(superuser(lakebase_fake, name), autocommit=True) as db:
            db.execute("CREATE FUNCTION public.added() RETURNS int RETURN 1")
            with pytest.raises(ValueError, match=r"every role: public\.added\(\)"):
                await provision_stores(
                    target, admin, [APP], platform_extensions=["vector"]
                )
            db.execute("ALTER EXTENSION vector ADD FUNCTION public.added()")
        await provision_stores(target, admin, [APP], platform_extensions=["vector"])


async def test_the_login_closes_the_functions_it_owns_in_a_named_extension(
    lakebase_fake: LakebaseFake,
) -> None:
    target = deployment(DataBinding(HOSTED))
    with platform_database(lakebase_fake) as (name, admin):
        before = open_functions(lakebase_fake, name)
        with psycopg.connect(superuser(lakebase_fake, name), autocommit=True) as db:
            db.execute("CREATE FUNCTION public.mine() RETURNS int RETURN 1")
            db.execute("ALTER FUNCTION public.mine() OWNER TO batten_provisioner")
            db.execute("ALTER EXTENSION vector ADD FUNCTION public.mine()")
            assert open_functions(lakebase_fake, name) == before + 1
            for _ in range(2):
                await provision_stores(
                    target, admin, [APP], platform_extensions=["vector"]
                )
            assert open_functions(lakebase_fake, name) == before
            may = "has_function_privilege('batten_store_runtime', 'public.mine()', 'EXECUTE')"
            assert db.execute(q(f"SELECT {may}")).fetchone() == (True,)


async def test_a_run_without_the_option_removes_the_recorded_name(
    lakebase_fake: LakebaseFake, caplog: pytest.LogCaptureFixture
) -> None:
    """Only a deployment without UMF tables passes without the option."""
    target = deployment(DataBinding())
    with platform_database(lakebase_fake) as (name, admin):
        hosted = HostedConnection(
            lakebase_fake.conninfo(name, APP), lakebase_fake.credentials().password_sync
        )
        for named in (["vector"], []):
            await provision_stores(target, admin, [APP], platform_extensions=named)
            with psycopg.connect(superuser(lakebase_fake, name)) as db:
                kept = db.execute(
                    "SELECT extension FROM batten_store.store_platform_extensions"
                ).fetchall()
            assert kept == [(extension,) for extension in named]
            caplog.clear()
            with caplog.at_level(logging.WARNING, "batten.postgres"):
                async with store_family(target, hosted.conninfo, hosted.async_password):
                    pass
            assert ("the operator accepted this" in caplog.text) == bool(named)


async def test_a_fallback_of_the_named_extension_is_refused(
    lakebase_fake: LakebaseFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This PostgreSQL has no `lakebase_vector`, so pgvector plays the fallback of an
    extension that is not available."""
    monkeypatch.setitem(_extensions.FALLBACK_EXTENSIONS, "absent", "vector")
    needs = [Component("example", (), ("absent",))]
    with lakebase_fake.database() as name:
        admin = superuser(lakebase_fake, name)
        with pytest.raises(ValueError, match="extension unavailable: absent"):
            await migrate(
                admin, "batten_store", [APP], needs, platform_extensions=["absent"]
            )
        await migrate(admin, "batten_store", [APP], needs)


async def test_only_plpgsql_event_trigger_functions_do_not_count(
    lakebase_fake: LakebaseFake,
) -> None:
    with platform_database(lakebase_fake) as (name, admin):
        with psycopg.connect(superuser(lakebase_fake, name), autocommit=True) as db:
            db.execute(
                "CREATE FUNCTION public.native_hook() RETURNS event_trigger"
                " LANGUAGE internal AS 'int4pl'"
            )
        with pytest.raises(ValueError, match=r"every role: public\.native_hook\(\)"):
            await provision_stores(
                deployment(DataBinding(HOSTED)),
                admin,
                [APP],
                platform_extensions=["vector"],
            )


def test_the_command_takes_the_option(
    lakebase_fake: LakebaseFake,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = deployment(DataBinding(HOSTED))
    monkeypatch.setattr(command, "admit", lambda *_: target)
    argv = ["bundle", "deployment", "--login", APP]
    with platform_database(lakebase_fake) as (name, _):
        dsn = lakebase_fake.provisioning_dsn(name)
        monkeypatch.setenv("BATTEN_PROVISION_DATABASE_URL", dsn)
        assert command.stores_migrate_command(argv) == 2
        assert "functions not owned: vector" in capsys.readouterr().err
        more = [*argv, "--platform-extension", "vector"]
        assert command.stores_migrate_command(more) == 0
        assert '"vector"' in capsys.readouterr().out


async def test_a_refused_platform_extension_leaves_nothing_behind(
    lakebase_fake: LakebaseFake,
) -> None:
    target = deployment(DataBinding(HOSTED))
    with platform_database(lakebase_fake) as (name, admin):
        with psycopg.connect(superuser(lakebase_fake, name), autocommit=True) as db:
            db.execute("CREATE FUNCTION public.other() RETURNS int RETURN 1")
            with pytest.raises(ValueError, match="executable by every role"):
                await provision_stores(
                    target, admin, [APP], platform_extensions=["vector"]
                )
            with pytest.raises(ValueError, match="extension not needed: other"):
                await provision_stores(
                    target, admin, [APP], platform_extensions=["vector", "other"]
                )
            found = db.execute("SELECT to_regnamespace('batten_store')").fetchone()
            assert found == (None,)
    with lakebase_fake.database() as name:
        with pytest.raises(ValueError, match="not platform-owned: vector"):
            await provision_stores(
                target,
                superuser(lakebase_fake, name),
                [APP],
                platform_extensions=["vector"],
            )


async def test_umf_still_refuses_tables_beside_an_accepted_extension(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        with psycopg.connect(superuser(lakebase_fake, name), autocommit=True) as db:
            db.execute("CREATE EXTENSION vector")
            db.execute("GRANT ALL ON SCHEMA public TO batten_provisioner")
        admin = HostedConnection(lakebase_fake.provisioning_dsn(name))
        await provision_stores(
            deployment(DataBinding(HOSTED)),
            admin,
            [APP],
            platform_extensions=["vector"],
        )
        with pytest.raises(CatalogError, match="external-authority-present"):
            install(lakebase_fake, name)
    with lakebase_fake.database() as name:
        install(lakebase_fake, name)
        with psycopg.connect(superuser(lakebase_fake, name), autocommit=True) as db:
            db.execute("CREATE EXTENSION vector")
            db.execute("GRANT ALL ON SCHEMA public TO batten_provisioner")
        admin = HostedConnection(lakebase_fake.provisioning_dsn(name))
        await provision_stores(
            deployment(DataBinding(HOSTED)),
            admin,
            [APP],
            platform_extensions=["vector"],
        )


__all__ = ["lakebase_fake"]
