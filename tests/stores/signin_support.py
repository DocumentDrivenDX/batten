from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from batten.hosting.signin import (
    MemorySignInData,
    MemorySignInStore,
    NewSession,
    RenewalKeys,
    SignInStore,
    digest,
)
from batten.postgres import ConnectionSource, SourceSettings, migrate
from batten.postgres.identity import COMPONENT
from batten.postgres.signin import PostgresSignInStore
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

ISSUER = "https://accounts.example.test"
OTHER = "https://other.example.test"
APP = "fabricated.app"
START = datetime(2026, 1, 1, tzinfo=UTC)


def handle() -> str:
    return secrets.token_urlsafe(32)


@dataclass
class Family:
    first: MemorySignInStore | PostgresSignInStore
    second: MemorySignInStore | PostgresSignInStore
    other: MemorySignInStore | PostgresSignInStore
    retired: MemorySignInStore | PostgresSignInStore
    now: list[datetime]
    admin: str | None = None
    schema: str | None = None
    runtime: str | None = None
    data: MemorySignInData | None = None

    async def create(self, subject: str = "invented-subject", **changes) -> str:
        session = handle()
        value = NewSession(
            ISSUER,
            subject,
            renewal="invented-credential",
            initial_nonce="invented-nonce",
        )
        assert await self.first.create_session(session, replace(value, **changes))
        return session

    def advance(self, seconds: int) -> None:
        self.now[0] += timedelta(seconds=seconds)

    async def stored(self, session: str) -> tuple | None:
        if self.data is not None:
            found = self.data.sessions.get((APP, digest(session)))
            if found is None:
                return None
            record = found.renewal
            sealed = record.sealed
            return (
                digest(session),
                sealed.ciphertext if sealed else None,
                sealed.version if sealed else None,
                record.initial_nonce_hash,
                record.generation,
                record.state,
                found.ended_reason,
            )
        assert self.admin is not None and self.schema is not None
        async with await psycopg.AsyncConnection.connect(self.admin) as conn:
            result = await conn.execute(
                sql.SQL(
                    "SELECT session_hash, encrypted_renewal_key, renewal_key_version, initial_nonce_hash,"
                    " generation, renewal_state, ended_reason FROM {}.sign_in_sessions"
                    " WHERE application=%s AND session_hash=%s"
                ).format(sql.Identifier(self.schema)),
                (APP, digest(session)),
            )
            return await result.fetchone()

    async def corrupt(self, session: str) -> None:
        hashed = digest(session)
        if self.data is not None:
            row = self.data.sessions[(APP, hashed)]
            sealed = row.renewal.sealed
            assert sealed is not None
            self.data.sessions[(APP, hashed)] = replace(
                row,
                renewal=replace(
                    row.renewal,
                    sealed=replace(sealed, ciphertext=b"fabricated-invalid-ciphertext"),
                ),
            )
            return
        assert self.admin is not None and self.schema is not None
        async with await psycopg.AsyncConnection.connect(self.admin) as conn:
            await conn.execute(
                sql.SQL(
                    "UPDATE {}.sign_in_sessions SET encrypted_renewal_key=%s WHERE application=%s AND session_hash=%s"
                ).format(sql.Identifier(self.schema)),
                (b"fabricated-invalid-ciphertext", APP, hashed),
            )


@pytest.fixture(
    params=["memory", pytest.param("postgres", marks=pytest.mark.integration)]
)
async def family(request) -> AsyncIterator[Family]:
    one, two = secrets.token_bytes(32), secrets.token_bytes(32)
    original = RenewalKeys("v1", {"v1": one})
    rotated = RenewalKeys("v2", {"v1": one, "v2": two})
    retired = RenewalKeys("v2", {"v2": two})
    now = [START]

    def clock() -> datetime:
        return now[0]

    if request.param == "memory":
        data = MemorySignInData()
        yield Family(
            MemorySignInStore(APP, original, data=data, clock=clock),
            MemorySignInStore(APP, rotated, data=data, clock=clock),
            MemorySignInStore("other.app", original, data=data, clock=clock),
            MemorySignInStore(APP, retired, data=data, clock=clock),
            now,
            data=data,
        )
        return

    admin = request.config.getoption("--signin-test-pg")
    if admin is None:
        admin = request.getfixturevalue("pg_server").admin
    assert str(conninfo_to_dict(admin).get("host", "")).startswith("/")
    schema = "signin_" + secrets.token_hex(6)
    login = schema + "_login"
    async with await psycopg.AsyncConnection.connect(admin, autocommit=True) as conn:
        assert conn.info.server_version // 10000 == 18
        await conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER").format(sql.Identifier(login))
        )
    runtime = make_conninfo(admin, user=login)
    sources = [ConnectionSource(SourceSettings(runtime, schema)) for _ in range(4)]
    try:
        previous = replace(COMPONENT, migrations=COMPONENT.migrations[:-1])
        assert await migrate(admin, schema, [login], [previous]) == {"identity": 3}
        assert await migrate(admin, schema, [login], [COMPONENT]) == {"identity": 4}
        for source in sources:
            await source.prepare([COMPONENT])
        yield Family(
            PostgresSignInStore(
                sources[0], APP, original, clock=clock, admin_conninfo=admin
            ),
            PostgresSignInStore(
                sources[1], APP, rotated, clock=clock, admin_conninfo=admin
            ),
            PostgresSignInStore(
                sources[2], "other.app", original, clock=clock, admin_conninfo=admin
            ),
            PostgresSignInStore(
                sources[3], APP, retired, clock=clock, admin_conninfo=admin
            ),
            now,
            admin,
            schema,
            runtime,
        )
    finally:
        for source in sources:
            await source.aclose()
        async with await psycopg.AsyncConnection.connect(
            admin, autocommit=True
        ) as conn:
            await conn.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema)
                )
            )
            for role in (login, schema + "_runtime", schema + "_owner"):
                await conn.execute(
                    sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role))
                )


async def register(store: SignInStore, issuer: str = ISSUER) -> None:
    await store.register_issuer(issuer, "fabricated-client", ("member", "staff"))
