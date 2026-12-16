"""The fabricated library of `row_rule_model`, installed and open on either backend."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncGenerator, Generator, Mapping
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import psycopg
from batten.contracts import Actor
from batten.tables.batch import BatchDeclaration
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.local import LocalTables, initialize
from batten.umf_postgres.local.tables import grant_batch, install_tables
from lakebase_fake import APP, LakebaseFake
from psycopg.conninfo import make_conninfo
from row_rule_model import CONFIGURATION, model

PEOPLE = {p: f"library_{p}" for p in ("alex", "blake", "casey")}
MEMBERSHIPS = {"editors": ["alex", "blake"]}
DETAIL = {"shelf": {"aisle": 3}, "tags": ["blue", "green"]}


class Everyone:
    """Operation authority allows everything, so a refusal can only be the row rule's."""

    async def check(self, actor: Actor, operation: str) -> bool:
        return True


@dataclass
class Library:
    tables: LocalTables | HostedTables
    admin: str  # superuser conninfo, for the batch role and for ground truth

    async def run(
        self, person: str, operation: str, key: str | None = None, **inputs: str
    ) -> Mapping[str, Any]:
        return await self.tables.provider.execute(
            Actor(person),
            operation,
            {name: {"string": value} for name, value in inputs.items()},
            key=key,
            phase="invoke",
            mutation=key is not None,
        )

    async def listed(self, person: str, record: str, field: str) -> list[str]:
        answer = await self.run(person, f"list_{record}")
        assert "error" not in answer, answer
        rows = cast("list[dict[str, str]]", answer["table"]["rows"])
        return [row[field] for row in rows]

    def batch(self) -> AbstractContextManager[psycopg.Connection[Any]]:
        return batch(self.admin)


@contextmanager
def batch(admin: str) -> Generator[psycopg.Connection[Any]]:
    """The application's batch identity, which alone may write the access record."""
    with psycopg.connect(admin) as db:
        db.execute("SET ROLE library_batch")
        yield db


def seed(admin: str) -> None:
    """Both documents are granted to the editors. Blake is excluded from `plan`, so the
    batch leaves that row out; casey holds no grant at all."""
    with batch(admin) as db:
        for document in ("plan", "guide"):
            db.execute(
                "INSERT INTO library_app.document VALUES (%s, %s, %s)",
                (document, document.title(), json.dumps(DETAIL)),
            )
            db.execute(
                "INSERT INTO library_app.note VALUES (%s, %s, %s)",
                (f"on-{document}", document, "fabricated"),
            )
        for document, person in (
            ("plan", "alex"),
            ("guide", "alex"),
            ("guide", "blake"),
        ):
            db.execute(
                "INSERT INTO library_app.access VALUES (%s, %s)",
                (document, PEOPLE[person]),
            )


@asynccontextmanager
async def open_library(
    tmp_path: Path, fake: LakebaseFake | None, batch: BatchDeclaration | None = None
) -> AsyncGenerator[Library, None]:
    """`LocalTables`, or `HostedTables` on `fake`, seeded as `seed` says."""
    source = tmp_path / "library.umf.json"
    source.write_text(json.dumps(model()))
    if fake is None:
        data = tmp_path / "data"
        await initialize(data, source, CONFIGURATION, PEOPLE, MEMBERSHIPS)
        tables = LocalTables(data, source, Everyone(), batch=batch)
        await tables.open()
        found = Library(tables, tables.server.get_uri())
        seed(found.admin)
        yield found
        await tables.aclose()
        return
    with fake.database() as name:
        with psycopg.connect(fake.provisioning_dsn(name), autocommit=True) as admin:
            install_tables(admin, source, CONFIGURATION, PEOPLE, MEMBERSHIPS, APP)
            if batch is not None:
                assert grant_batch(admin, APP) == "library_batch"
        credentials = fake.credentials()
        connection = HostedConnection(
            fake.conninfo(name, APP), credentials.password_sync, credentials.invalidate
        )
        hosted = HostedTables(connection, source, Everyone(), os.urandom(64), batch)
        await hosted.open()
        found = Library(hosted, make_conninfo(fake.admin, dbname=name))
        seed(found.admin)
        yield found
        await hosted.aclose()
