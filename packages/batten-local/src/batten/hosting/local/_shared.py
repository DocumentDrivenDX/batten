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
    def identify(actor: Actor) -> Any:
        found = people.permanent_id(actor)
        entry = people.entry(actor.subject)
        if found is None or entry is None:
            return None
        roles = entry.get("roles", [])
        if not isinstance(roles, list):
            return None
        try:
            return local_person(found, [str(role) for role in roles])
        except ValueError:
            return None

    return identify


class SharedStore:
    def __init__(self, tables: LocalTables, application: str) -> None:
        self._tables, self._application = tables, application
        self._source: ConnectionSource | None = None
        self._log: LocalObservations | None = None

    async def provision(self) -> None:
        async with self._tables.administrator(LOGIN) as conninfo:
            await migrate(conninfo, SCHEMA, [LOGIN], [AUDIT, IDENTITY])

    async def open(self, people: LocalPeople, log: LocalObservations) -> None:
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
