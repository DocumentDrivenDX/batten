"""The local host on a shared table installation (SD-035 3.8): who each call is signed for,
and the stores schema where each person's first admission and every audit frame are committed,
the admission row and its frame in one transaction, as on Databricks."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from batten.contracts import Actor
from batten.hosting.invited import FirstAdmissions
from batten.postgres import ConnectionSource, SourceSettings, migrate
from batten.postgres.audit import COMPONENT as AUDIT
from batten.postgres.audit import PostgresAudit
from batten.postgres.identity import COMPONENT as IDENTITY
from batten.postgres.identity import PostgresPeopleSeen
from batten.umf_postgres.local import LocalTables, local_person

from ._invited import SCHEMA, LocalPeople
from ._observations import LocalObservations

LOGIN = "batten_shared_login"


def signed(people: LocalPeople) -> Callable[[Actor], Any]:
    """The provider's resolver: a person statement for the permanent id of whom the gate
    admitted, with the roles it gives them, or None to refuse the call."""

    def identify(actor: Actor) -> Any:
        found = people.permanent(actor)
        entry = people.entry(actor.subject)
        if found is None or entry is None:
            return None
        roles = entry.get("roles", [])
        if not isinstance(roles, list):
            return None
        try:
            return local_person(found[0], [str(role) for role in roles])
        except ValueError:
            return None

    return identify


class SharedStore:
    """The audit and identity components of the stores schema in the local cluster, created
    by `provision` at `init` and opened by `open` as a login that owns nothing."""

    def __init__(self, tables: LocalTables, application: str) -> None:
        self._tables, self._application = tables, application
        self._source: ConnectionSource | None = None
        self._log: LocalObservations | None = None

    async def provision(self) -> None:
        async with self._tables.administrator(LOGIN) as conninfo:
            await migrate(conninfo, SCHEMA, [LOGIN], [AUDIT, IDENTITY])

    async def open(self, people: LocalPeople, log: LocalObservations) -> None:
        """Commit every audit frame here first, and record each first admission."""
        settings = SourceSettings(self._tables.conninfo(LOGIN), SCHEMA, max_size=4)
        source = ConnectionSource(settings, name="batten.shared")
        try:
            await source.prepare([AUDIT, IDENTITY])
        except BaseException:
            await source.aclose()
            raise
        self._source, self._log = source, log
        log.durable = PostgresAudit(source, self._application).append
        seen = PostgresPeopleSeen(source, self._application)
        people.first_admissions = FirstAdmissions(seen, log)

    async def aclose(self) -> None:
        source, self._source = self._source, None
        if self._log is not None:
            self._log.durable = None
        if source is not None:
            await source.aclose()


__all__ = ["LOGIN", "SharedStore", "signed"]
