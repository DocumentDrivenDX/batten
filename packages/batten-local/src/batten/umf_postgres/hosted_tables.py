from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import logging
from collections.abc import AsyncGenerator, Callable, Collection, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar, cast

import psycopg
from batten.contracts import WORKSPACE_PERSON, Identity, InstalledPerson
from batten.entitlements import EntitlementRow
from batten.tables.batch import BatchDeclaration
from psycopg import sql

from . import Identify, NativeBinding, UmfTableProvider, create_umf_provider
from .batch import UmfBatchTables
from .entitlement_rows import (
    APPLICATION,
    count_malformed,
    read_as_batch,
    refuse_malformed,
)
from .hosted import HostedConnection
from .signing import (
    batch_identity,
    check_shared,
    fingerprint,
    observe_head,
    shared_profile,
)

if TYPE_CHECKING:
    from umf_access.unified import AsyncSession, SessionIdentity
    from umf_access.unified.signed_identity import IdentitySigner

META_SCHEMA = "batten_tables"
ADDED = "people_added"
NOT_INSTALLED = "tables are not installed; run tables-migrate --install"
UNSIGNED = "a shared installation needs the host's identity key"
NOT_SHARED = "an identity key applies to a shared installation only"
READS_KEY = "the runtime login can reach the identity keys; it must not"
OTHER_LOGIN = "the runtime login is not the installation's identity host login"
KEY_PRIVILEGE = (
    "SELECT pg_catalog.has_table_privilege(c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')"
    " OR pg_catalog.has_any_column_privilege(c.oid, 'SELECT, INSERT, UPDATE')"
    " FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = %s AND c.relname = 'umf_identity_keys'"
)
T = TypeVar("T")
LOG = logging.getLogger(__name__)


def read_installation(connection: psycopg.Connection[Any]) -> dict[str, Any]:
    row = connection.execute(
        sql.SQL("SELECT metadata FROM {}.installation").format(
            sql.Identifier(META_SCHEMA)
        )
    ).fetchone()
    if row is None:
        raise ValueError(NOT_INSTALLED)
    metadata: dict[str, Any] = row[0]
    return metadata


def read_added(connection: psycopg.Connection[Any]) -> dict[str, str]:
    if connection.execute(
        "SELECT pg_catalog.to_regclass(%s)", (f"{META_SCHEMA}.{ADDED}",)
    ).fetchone() == (None,):
        return {}
    rows = connection.execute(
        sql.SQL("SELECT subject, user_id FROM {}.{}").format(
            sql.Identifier(META_SCHEMA), sql.Identifier(ADDED)
        )
    ).fetchall()
    return {subject: user_id for subject, user_id in rows}


def host_material(raw: str) -> bytes:
    try:
        material = base64.urlsafe_b64decode(raw.strip() + "=" * (-len(raw.strip()) % 4))
    except (binascii.Error, ValueError):
        raise ValueError("BATTEN_HOST_MATERIAL is not base64url") from None
    if len(material) != 64:
        raise ValueError("BATTEN_HOST_MATERIAL must be 64 bytes")
    return material


async def _settled(work: Callable[[], T]) -> T:
    task = asyncio.create_task(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.shield(task)
        raise


def _installed(metadata: dict[str, Any]) -> tuple[Any, Any]:
    return metadata["bundle"]["bundleDigest"], metadata["reference"]["headDigest"]


class HostedTables:
    def __init__(
        self,
        connection: HostedConnection,
        model: Path,
        authority: Identity,
        material: bytes,
        batch: BatchDeclaration | None = None,
        *,
        entitlements: bool = False,
        people: bool = True,
        added: Callable[[dict[str, str]], None] | None = None,
        signer: IdentitySigner | None = None,
        identify: Identify | None = None,
    ):
        if len(material) != 64:
            raise ValueError("invalid host material")
        if (signer is None) != (identify is None):
            raise ValueError("an identity key and who each call is for go together")
        self._signer = signer
        self.connection, self.model, self._material = connection, model, material
        self._people, self._added = people, added
        self._session: AsyncSession | None = None
        self._entitled = entitlements
        self.metadata: dict[str, Any] = {}
        self.added: dict[str, str] = {}
        self.batch = UmfBatchTables(batch)
        self.provider: UmfTableProvider = create_umf_provider(
            self._native, authority, self.batch.writes, identify
        )

    async def open(self) -> None:
        from umf_access.unified import SessionIdentity

        await _settled(self._open)
        if self._added is not None:
            self._added(self.added)
        await self.provider.prepare()
        if self._session is None:
            raise RuntimeError("native session was not prepared")
        if self._signer is not None:
            identity: Any = batch_identity()
        elif self._people:
            identity = SessionIdentity("person", next(iter(self.metadata["people"])))
        else:
            identity = SessionIdentity("batch", APPLICATION)
        await observe_head(
            self._session,
            identity,
            self.metadata["bundle"],
            self.metadata["reference"],
            self._signer is not None,
        )

    async def installed_unchanged(self) -> bool:
        def read() -> bool:
            with self.connection.session() as db:
                return _installed(read_installation(db)) == _installed(self.metadata)

        return await _settled(read)

    def _open(self) -> None:
        with self.connection.connect() as db:
            if db.info.server_version // 10000 != 18:
                raise ValueError("PostgreSQL 18 required")
            try:
                self.metadata = read_installation(db)
            except psycopg.errors.UndefinedTable:
                raise ValueError(NOT_INSTALLED) from None
            self._check_profile(db)
            people = self.metadata["people"]
            self.added = {s: u for s, u in read_added(db).items() if s in people}
            for role in self._batch_roles().values():
                if db.execute(
                    "SELECT pg_has_role(current_user, %s, 'SET')", (role,)
                ).fetchone() != (True,):
                    raise ValueError(
                        "the login may not act as the batch role; "
                        "run tables-migrate --grant-batch"
                    )
        digest = hashlib.sha256(self.model.read_bytes()).hexdigest()
        if digest != self.metadata["bundle"]["sourceDigest"]:
            raise ValueError("installed model differs; startup never migrates")

    def _check_profile(self, db: psycopg.Connection[Any]) -> None:
        configuration = self.metadata["bundle"]["configuration"]
        if not shared_profile(configuration):
            if self._signer is not None:
                raise ValueError(NOT_SHARED)
            return
        if self._signer is None:
            raise ValueError(UNSIGNED)
        check_shared(configuration)
        if db.execute("SELECT session_user").fetchone() != (
            configuration["identityHostLogin"],
        ):
            raise ValueError(OTHER_LOGIN)
        if db.execute(KEY_PRIVILEGE, (configuration["schema"],)).fetchone() != (False,):
            raise ValueError(READS_KEY)
        LOG.info(
            "signing as identity key %s, fingerprint %s",
            self._signer.key_id,
            fingerprint(self._signer.key),
        )

    @asynccontextmanager
    async def _connect(self, identity: SessionIdentity) -> AsyncGenerator[Any, None]:
        name = self.metadata["bundle"]["configuration"]["module"]
        async with self.connection.asession(
            application_name=f"batten.{name}.{identity.subject}"
        ) as connection:
            yield connection

    def _batch_roles(self) -> dict[str, str]:
        return self.batch.registry(self.metadata, self._entitled or not self._people)

    def _policy(self) -> Any:
        from umf_access.unified import SessionPolicy
        from umf_access.unified.shared_session import SharedRolePolicy

        configuration = self.metadata["bundle"]["configuration"]
        if self._signer is not None:
            return SharedRolePolicy(
                configuration["personRole"],
                configuration["batchRole"],
                configuration["schema"],
                signer=self._signer,
                host_login=configuration["identityHostLogin"],
                catalog_only=True,
            )
        return SessionPolicy(
            self.metadata["people"] if self._people else {},
            self._batch_roles(),
            configuration["schema"],
            catalog_only=True,
        )

    def _native(self) -> NativeBinding:
        from umf_access.unified import AsyncSession, NativeTableBinding

        metadata = self.metadata
        session = AsyncSession(self._connect, self._policy())
        self._session = session
        native = cast(
            NativeBinding,
            NativeTableBinding(
                session,
                metadata["bundle"],
                metadata["reference"],
                metadata["binding"],
                cursor_secret=self._material[:32],
                outcome_secret=self._material[32:],
            ),
        )
        self.batch.bind(native, batch_identity() if self._signer is not None else None)
        return native

    async def entitlement_rows(
        self, table: str, subjects: Collection[str], ids: Collection[str]
    ) -> list[EntitlementRow]:
        if not self._entitled:
            raise RuntimeError("the application declares no entitlements")
        return await read_as_batch(
            self._session,
            self.metadata,
            table,
            subjects,
            ids,
            batch_identity() if self._signer is not None else None,
        )

    async def refuse_malformed_persons(self, table: str) -> None:
        if not self._entitled:
            raise RuntimeError("the application declares no entitlements")
        found = await count_malformed(
            self._session,
            self.metadata,
            table,
            batch_identity() if self._signer is not None else None,
        )
        refuse_malformed(found, table)

    @property
    def subjects(self) -> dict[str, str]:
        return {role: subject for subject, role in self.metadata["people"].items()}

    def installed(self, roster: Mapping[str, str]) -> dict[str, InstalledPerson]:
        if self._signer is not None:
            return {}
        found: dict[str, InstalledPerson] = {}
        for role, login in self.subjects.items():
            number = roster.get(login) or self.added.get(login)
            if number is None or not number.isdigit():
                raise ValueError(
                    "an installed person is on neither the roster nor the added "
                    "people, so the host cannot name their id"
                )
            found[role] = InstalledPerson(WORKSPACE_PERSON + number, login)
        return found

    async def aclose(self) -> None:
        self.batch.bind(None)
        await self.provider.aclose()


__all__ = ["HostedTables", "host_material", "read_added", "read_installation"]
