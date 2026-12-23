"""Local-only resource composition; ordinary startup never deploys schema."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncGenerator, Callable, Collection, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar, cast

import psycopg
from batten.contracts import Actor, Identity
from batten.entitlements import EntitlementRow
from batten.tables.batch import BatchDeclaration
from batten.umf_postgres import NativeBinding, UmfTableProvider, create_umf_provider
from batten.umf_postgres.batch import UmfBatchTables
from batten.umf_postgres.entitlement_rows import read_as_batch
from batten.umf_postgres.hosted_tables import KEY_PRIVILEGE, READS_KEY
from batten.umf_postgres.signing import (
    batch_identity,
    check_shared,
    identity_signer,
    person,
    shared_profile,
)
from opentelemetry.trace import TracerProvider
from pgserver.postgres_server import get_server
from psycopg import sql

from ._local_install import PreparedLocalInstall
from ._local_shared import minted, read_key

if TYPE_CHECKING:
    from umf_access.unified import AsyncSession, SessionIdentity
    from umf_access.unified.signed_identity import IdentitySigner

_T = TypeVar("_T")
LOG = logging.getLogger("batten.umf_postgres.local")


async def settled(work: Callable[[], _T]) -> _T:
    task = asyncio.create_task(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.shield(task)
        raise


async def initialize(
    data: Path,
    model: Path,
    configuration: dict[str, object],
    people: dict[str, str],
    memberships: dict[str, list[str]],
    *,
    prepared: PreparedLocalInstall | None = None,
    shared: bool = False,
) -> None:
    if prepared is not None:
        if shared:
            raise ValueError("a prepared installation names its own profile")
        from ._local_install import install_local

        await settled(
            lambda: install_local(
                data, model, configuration, people, memberships, prepared
            )
        )
        return
    from ._deployment import initialize as initialize_sync

    await settled(
        lambda: initialize_sync(
            data, model, configuration, people, memberships, shared=shared
        )
    )


def _create_login(administrator: str, login: str) -> None:
    with psycopg.connect(administrator, autocommit=True) as admin:
        if admin.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s", (login,)
        ).fetchone():
            return
        admin.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
            ).format(sql.Identifier(login))
        )


def local_person(subject: str, roles: Sequence[str]) -> Any:
    """A person statement the local host signs: its own `local:` ids too (SD-035 3.8)."""
    return person(subject, roles, local=True)


class LocalTables:
    """The application's tables in the local cluster. On a shared installation (SD-035 3.8)
    `open` reads the identity key and the provider signs each call for whom `identify` names;
    the host connects as the installation's host login, never as the cluster's owner."""

    def __init__(
        self,
        data: Path,
        model: Path,
        authority: Identity,
        tracer_provider: TracerProvider | None = None,
        batch: BatchDeclaration | None = None,
        *,
        entitlements: bool = False,
    ):
        self.data, self.model, self.tracer_provider = data, model, tracer_provider
        self.server: Any = None
        self._uri = ""
        self._session: AsyncSession | None = None
        self._entitled = entitlements
        self._signer: IdentitySigner | None = None
        self.metadata: dict[str, Any] = {}
        self.batch = UmfBatchTables(batch)  # for the host to bind, never an execution
        self.provider = create_umf_provider(
            self._native, authority, self.batch.writes, local=True
        )

    @property
    def shared(self) -> bool:
        """Whether the open installation is on UMF's shared profile."""
        return self._signer is not None

    async def open(self, identify: Callable[[Actor], Any] | None = None) -> None:
        """`identify`, who each call is for, is needed on a shared installation only."""
        from umf_access.unified import SessionIdentity, observe_table_head_async

        await settled(self._open)
        if self._signer is not None:
            if identify is None:
                raise ValueError("a shared installation needs who each call is for")
            self.provider.sign(identify)
        await self.provider.prepare()
        if self._session is None:
            raise RuntimeError("native session was not prepared")
        identity: Any = (
            batch_identity()
            if self._signer is not None
            else SessionIdentity("person", next(iter(self.metadata["people"])))
        )
        await observe_table_head_async(
            self._session,
            identity,
            self.metadata["bundle"],
            self.metadata["reference"],
        )

    def _open(self) -> None:
        if not (self.data / "pgdata/PG_VERSION").is_file():
            raise ValueError("explicit local initialization required")
        self.metadata = json.loads((self.data / "deployment.json").read_text())
        digest = hashlib.sha256(self.model.read_bytes()).hexdigest()
        if digest != self.metadata["bundle"]["sourceDigest"]:
            raise ValueError("installed model differs; startup never migrates")
        configuration = self.metadata["bundle"]["configuration"]
        if shared_profile(configuration):
            check_shared(configuration)
            self._signer, shown = identity_signer(read_key(self.data))
        self.server = get_server(self.data / "pgdata", cleanup_mode="stop")
        self._uri = self.server.get_uri()
        if self._signer is not None:
            self._uri = self.conninfo(configuration["identityHostLogin"])
            with psycopg.connect(self._uri) as db:
                if db.execute(KEY_PRIVILEGE, (configuration["schema"],)).fetchone() != (
                    False,
                ):
                    raise ValueError(READS_KEY)
            LOG.info(
                "signing as identity key %s, fingerprint %s",
                self._signer.key_id,
                shown,
            )

    def permanent_ids(self, subjects: Collection[str]) -> dict[str, str]:
        """On a shared installation, the `local:` id of each development identity, minted
        and kept in `deployment.json` the first time it is asked for."""
        if self._signer is None:
            raise RuntimeError("permanent ids belong to a shared installation")
        return minted(self.data, self.metadata, subjects)

    @asynccontextmanager
    async def administrator(self, login: str) -> AsyncGenerator[str]:
        """The administrator's connection string, to create a capability store in the
        initialized cluster before the host opens it. `login`, created here if it is missing,
        is the role that then opens the store; it owns nothing."""
        if self.server is not None:
            raise ValueError("a store is created before the local host opens")
        if not (self.data / "pgdata/PG_VERSION").is_file():
            raise ValueError("explicit local initialization required")
        server = await settled(
            lambda: get_server(self.data / "pgdata", cleanup_mode="stop")
        )
        try:
            await settled(lambda: _create_login(server.get_uri(), login))
            yield server.get_uri()
        finally:
            await settled(server.cleanup)

    def conninfo(self, login: str) -> str:
        """The open cluster's connection string for `login`."""
        if self.server is None:
            raise RuntimeError("the local host is not open")
        return self.server.get_postmaster_info().get_uri(
            user=login, database="postgres"
        )

    @asynccontextmanager
    async def _connection(self, identity: SessionIdentity) -> AsyncGenerator[Any, None]:
        connection = await psycopg.AsyncConnection.connect(
            self._uri,
            application_name="batten."
            + self.metadata["bundle"]["configuration"]["module"]
            + "."
            + identity.subject,
        )
        try:
            if self.tracer_provider is not None:
                from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

                connection = PsycopgInstrumentor.instrument_connection(
                    connection, tracer_provider=self.tracer_provider
                )
            yield connection
        finally:
            await connection.close()

    def _native(self) -> NativeBinding:
        from umf_access.unified import AsyncSession, NativeTableBinding

        metadata = self.metadata
        session = AsyncSession(self._connection, self._policy())
        self._session = session
        material = (self.data / "host-material.bin").read_bytes()
        if len(material) != 64:
            raise ValueError("invalid local host material")
        native = cast(
            NativeBinding,
            NativeTableBinding(
                session,
                metadata["bundle"],
                metadata["reference"],
                metadata["binding"],
                cursor_secret=material[:32],
                outcome_secret=material[32:],
            ),
        )
        self.batch.bind(native, batch_identity() if self._signer is not None else None)
        return native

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
            self.metadata["people"],
            self.batch.registry(self.metadata, self._entitled),
            configuration["schema"],
            catalog_only=True,
        )

    async def entitlement_rows(
        self, table: str, subjects: Collection[str], ids: Collection[str]
    ) -> list[EntitlementRow]:
        """Rows of the application's entitlement record, read as its batch role."""
        if not self._entitled:  # the batch role may be there for `batch_tables` alone
            raise RuntimeError("the application declares no entitlements")
        return await read_as_batch(
            self._session,
            self.metadata,
            table,
            subjects,
            ids,
            batch_identity() if self._signer is not None else None,
        )

    @property
    def subjects(self) -> dict[str, str]:
        return {role: subject for subject, role in self.metadata["people"].items()}

    async def aclose(self) -> None:
        self.batch.bind(None)
        await self.provider.aclose()
        if self.server is not None:
            await settled(self.server.cleanup)
            self.server = None


__all__ = [
    "LocalTables",
    "PreparedLocalInstall",
    "UmfTableProvider",
    "initialize",
    "local_person",
]
