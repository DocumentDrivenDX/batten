"""pgvector and UMF tables in one database. PostgreSQL lets PUBLIC execute an extension's
functions, and UMF then refuses to install; the stores migration takes that right away when the
provisioning login owns the functions. Who owns them on Lakebase is not known."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks._relational import HOSTED, DataBinding
from batten.hosting.databricks._stores import provision_stores, store_family
from batten.hosting.databricks._stores_binding import StoresPlan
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


__all__ = ["lakebase_fake"]
