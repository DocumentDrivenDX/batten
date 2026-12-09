"""Generated D1 person mutations with an atomic, effect-only replay receipt."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import cast

from batten.contracts import OperationCall, OperationOutcome

from . import D1Database, D1Route, D1Statement, GeneratedD1Execution
from ._artifact import D1Artifact
from ._scope import permits_scope
from ._values import batch_rows

_KINDS = {"insert", "update", "delete"}
_TOKEN = object()


@dataclass(frozen=True, slots=True)
class D1WriteRoute:
    record: str
    kind: str


@dataclass(frozen=True, slots=True)
class _WriteTable:
    key: str
    fields: Mapping[str, str]
    statements: Mapping[str, str]
    command: str | None = None


@dataclass(frozen=True, slots=True, init=False)
class D1WriteArtifact:
    """The exact build-issued companion, bound to the admitted read artifact."""

    read: D1Artifact
    install: tuple[str, ...]
    guard: str
    record: str
    observe: str
    tables: Mapping[str, _WriteTable]

    def __init__(
        self, token: object, raw: Mapping[str, object], read: D1Artifact
    ) -> None:
        if token is not _TOKEN:
            raise ValueError("D1 write artifact must be admitted from pinned bytes")
        if (
            raw.get("version") != "umf.d1-write/1"
            or raw.get("readSha256") != read.digest
        ):
            raise ValueError("D1 write artifact differs from the read target")
        if raw.get("head") != read.head:
            raise ValueError("D1 write head differs")
        object.__setattr__(self, "read", read)
        install = raw.get("install")
        if type(install) is not list or len(cast(list[object], install)) != 3:
            raise ValueError("D1 write installer differs")
        object.__setattr__(
            self,
            "install",
            tuple(_sql(statement) for statement in cast(list[object], install)),
        )
        object.__setattr__(self, "guard", _sql(raw.get("guard")))
        object.__setattr__(self, "record", _sql(raw.get("record")))
        object.__setattr__(self, "observe", _sql(raw.get("observe")))
        tables = _mapping(raw.get("tables"))
        if not tables or not set(tables) <= set(read.tables):
            raise ValueError("D1 write record inventory differs")
        admitted = MappingProxyType({
            name: _table(value, read.tables[name].key, read.tables[name].fields)
            for name, value in tables.items()
        })
        object.__setattr__(self, "tables", admitted)

    @classmethod
    def admit(cls, body: bytes, digest: str, read: D1Artifact) -> D1WriteArtifact:
        if (
            type(body) is not bytes
            or not 0 < len(body) <= 512 * 1024
            or hashlib.sha256(body).hexdigest() != digest
        ):
            raise ValueError("D1 write artifact digest differs")
        value = _mapping(json.loads(body))
        if set(value) != {
            "version",
            "readSha256",
            "head",
            "install",
            "guard",
            "record",
            "observe",
            "tables",
        }:
            raise ValueError("D1 write artifact shape differs")
        return cls(_TOKEN, value, read)


def _sql(value: object) -> str:
    if type(value) is not str or not value or len(value.encode()) > 100_000:
        raise ValueError("D1 write SQL differs")
    return value


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError("D1 write object differs")
    return cast(Mapping[str, object], value)


def _table(value: object, key: str, read_fields: Mapping[str, str]) -> _WriteTable:
    table = _mapping(value)
    command = table.get("command")
    kinds = {"update"} if command is not None else _KINDS
    metadata = {"command"} if command is not None else set()
    if (
        set(table) != {"key", "fields", *kinds, *metadata}
        or table["key"] != key
        or (command is not None and (type(command) is not str or not command))
    ):
        raise ValueError("D1 write Record differs")
    fields = _mapping(table["fields"])
    if (
        not fields
        or key in fields
        or any(
            field not in read_fields or read_fields[field] != codec
            for field, codec in fields.items()
        )
    ):
        raise ValueError("D1 write Field codec differs")
    if command is not None and any(codec != "string" for codec in fields.values()):
        raise ValueError("D1 command inputs bind as string tokens only")
    return _WriteTable(
        key,
        MappingProxyType({field: read_fields[field] for field in fields}),
        MappingProxyType({kind: _sql(table[kind]) for kind in kinds}),
        cast(str | None, command),
    )


def _carrier(value: object, codec: str) -> object:
    if (
        codec == "string"
        and type(value) is str
        and "\x00" not in value
        and len(value.encode()) <= 65536
    ):
        return value
    if codec == "boolean" and type(value) is bool:
        return int(value)
    if (
        codec == "decimal2"
        and type(value) is str
        and re.fullmatch(r"-?(0|[1-9][0-9]{0,5})\.[0-9]{2}", value)
    ):
        cents = int(value.replace(".", ""))
        if value != "-0.00":
            return cents
    raise ValueError("D1 write input differs from its carrier")


def _bind_data(
    call: OperationCall, route: D1WriteRoute, table: _WriteTable
) -> tuple[object, ...]:
    if table.command is not None:
        expected = {table.key, *table.fields}
        if set(call.inputs) != expected:
            raise ValueError("D1 declared inputs differ")

        def text(name: str) -> object:
            value = _mapping(call.inputs[name])
            if set(value) != {"string"}:
                raise ValueError("D1 declared input requires a string token")
            return _carrier(value["string"], "string")

        return (
            *(text(field) for field in table.fields),
            text(table.key),
            call.actor.subject,
        )
    key = call.inputs.get("id")
    if type(key) is not str or not key:
        raise ValueError("D1 write primary key required")
    key = _carrier(key, "string")
    if route.kind == "delete":
        if set(call.inputs) != {"id"}:
            raise ValueError("D1 delete takes one primary key")
        return key, call.actor.subject
    values = _mapping(call.inputs.get("fields"))
    if set(call.inputs) != {"id", "fields"} or set(values) != set(table.fields):
        raise ValueError("D1 write requires the exact authorized field set")
    bound = tuple(
        _carrier(values[field], codec) for field, codec in table.fields.items()
    )
    return (
        (key, call.actor.subject, *bound)
        if route.kind == "insert"
        else (*bound, key, call.actor.subject)
    )


class D1Writes:
    """Run fixed mutations using the existing Host invoke/observe phases."""

    def __init__(
        self,
        database: D1Database,
        artifact: D1WriteArtifact,
        routes: Mapping[str, D1WriteRoute],
    ) -> None:
        if not routes or any(
            not operation
            or route.record not in artifact.tables
            or route.kind not in artifact.tables[route.record].statements
            for operation, route in routes.items()
        ):
            raise ValueError("D1 write routes differ")
        self._db, self._artifact = database, artifact
        self.routes = MappingProxyType(dict(routes))

    async def install(self) -> None:
        """Install the build-issued receipt table through a deployment-owned binding."""
        artifact = self._artifact
        statements = [
            self._db.prepare(sql) for sql in (*artifact.install, artifact.guard)
        ]
        rows = await self._db.batch(statements)
        if len(rows) != len(statements) or batch_rows(rows[-1]) != [
            {"head": artifact.read.head}
        ]:
            raise ValueError("D1 write installation differs")

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        if (
            call.scope is None
            or call.scope.principal != call.actor
            or not permits_scope(call.scope, self._artifact.read.source_digest)
        ):
            return _outcome("denied", "denied")
        key = call.key
        if (
            type(key) is not str
            or re.fullmatch(r"[a-f0-9-]{32,36}", key) is None
            or call.confirmation is not None
            or call.phase not in {"invoke", "observe"}
        ):
            return _outcome("invalid", "invalid_key")
        try:
            statements, route_pin, digest = self._statements(
                call, key, call.scope.application.id
            )
        except (ValueError, KeyError, UnicodeError):
            return _outcome("invalid", "invalid_input")
        try:
            return self._result(
                await self._db.batch(statements),
                len(statements),
                route_pin,
                digest,
                call.phase,
            )
        except Exception:
            return _outcome("uncertain", "native_unavailable")

    def _statements(
        self, call: OperationCall, key: str, application: str
    ) -> tuple[list[D1Statement], str, str | None]:
        artifact = self._artifact
        route = self.routes[call.operation]
        identity = (call.actor.subject, call.operation, key)
        statements = [self._db.prepare(artifact.guard)]
        table = artifact.tables[route.record]
        route_pin = _hash([
            application,
            artifact.read.module,
            route.record,
            route.kind,
            table.key,
            dict(table.fields),
        ])
        if table.command is not None:
            route_pin = _hash([route_pin, artifact.read.head, table.command])
        digest = None
        if call.phase == "invoke":
            values = _bind_data(call, route, table)
            digest = _hash([route_pin, values])
            statements.extend([
                self._db.prepare(table.statements[route.kind]).bind(*values, *identity),
                self._db.prepare(artifact.record).bind(*identity, route_pin, digest),
            ])
        elif table.command is not None:
            digest = _hash([route_pin, _bind_data(call, route, table)])
        elif call.inputs:
            raise ValueError("D1 observe only takes a replay key")
        statements.append(self._db.prepare(artifact.observe).bind(*identity))
        return statements, route_pin, digest

    def _result(
        self,
        rows: Sequence[object],
        count: int,
        route_pin: str,
        digest: str | None,
        phase: str,
    ) -> OperationOutcome:
        if len(rows) != count:
            return _outcome("uncertain", "native_unavailable")
        if batch_rows(rows[0]) != [{"head": self._artifact.read.head}]:
            return _outcome("unavailable", "schema_mismatch")
        receipt = batch_rows(rows[-1])
        if not receipt and phase == "observe":
            return _outcome("uncertain", "unobserved")
        if len(receipt) != 1 or type(receipt[0].get("affected")) is not int:
            return _outcome("uncertain", "native_unavailable")
        if receipt[0].get("route") != route_pin or (
            digest is not None and receipt[0].get("digest") != digest
        ):
            return (
                _outcome("uncertain", "unobserved")
                if phase == "observe"
                else _outcome("invalid", "idempotency_conflict")
            )
        return OperationOutcome(
            "succeeded", "", {"affected": cast(int, receipt[0]["affected"])}
        )


def _hash(value: object) -> str:
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def _outcome(status: str, code: str) -> OperationOutcome:
    return OperationOutcome(status, "", {}, code)


class D1ReadWriteExecution(GeneratedD1Execution):
    """Add explicit person mutation routes to the existing D1 read provider."""

    def __init__(
        self,
        database: D1Database,
        artifact: D1WriteArtifact,
        read_routes: Mapping[str, D1Route],
        write_routes: Mapping[str, D1WriteRoute],
        *,
        cursor_secret: bytes,
        joined_routes: Mapping[str, str] | None = None,
        capability_pins: Mapping[str, str] | None = None,
    ) -> None:
        if set(write_routes) & (set(read_routes) | set(joined_routes or {})):
            raise ValueError("D1 read and write routes must be disjoint")
        super().__init__(
            database,
            artifact.read,
            read_routes,
            cursor_secret=cursor_secret,
            joined_routes=joined_routes,
            capability_pins=capability_pins,
        )
        self.writes = D1Writes(database, artifact, write_routes)

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        if call.operation in self.writes.routes:
            return await self.writes.invoke(call)
        return await super().invoke(call)


__all__ = ["D1ReadWriteExecution", "D1WriteArtifact", "D1WriteRoute", "D1Writes"]
