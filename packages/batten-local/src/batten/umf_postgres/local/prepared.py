"""Execute one reviewed guarded command in an isolated local PostgreSQL store."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, LiteralString, cast

import psycopg
from batten.contracts import OperationCall, OperationOutcome
from pgserver.postgres_server import get_server
from psycopg import sql
from psycopg.types.json import Jsonb
from umf_codegen import compile_table_deployment

from . import settled
from .provision import create_guard_roles

_FIELDS = {
    "format",
    "physical",
    "seed",
    "actors",
    "targetTable",
    "sourceSha256",
    "operation",
    "inputs",
    "roles",
    "failureCodes",
    "sql",
}


@dataclass(frozen=True)
class PreparedCommand:
    digest: str
    value: dict[str, Any]

    @property
    def operation(self) -> str:
        return str(self.value["operation"])

    @property
    def actors(self) -> dict[str, Any]:
        return {actor["id"]: actor for actor in self.value["actors"]}


def load_prepared(path: Path, digest: str, source: str) -> PreparedCommand:
    with path.open("rb") as file:
        raw = file.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("trusted prepared command digest differs")
    decoded: object = json.loads(raw)
    if not isinstance(decoded, dict):
        raise ValueError("expected a prepared command object")
    value = cast(dict[str, Any], decoded)
    if (
        set(value) != _FIELDS
        or value["format"] != "umf.postgres-guarded-command/1"
        or value["sourceSha256"] != source
        or not isinstance(value["operation"], str)
        or not isinstance(value["inputs"], dict)
        or not isinstance(value["sql"], str)
        or not isinstance(value["actors"], list)
        or not isinstance(value["failureCodes"], list)
        or not isinstance(value["roles"], list)
    ):
        raise ValueError("unsupported prepared command or source digest")
    return PreparedCommand(digest, value)


def _ddl(command: PreparedCommand) -> list[str]:
    physical = command.value["physical"]
    compiled = compile_table_deployment(
        json.dumps(physical),
        configuration={
            "module": physical["modules"][0]["id"],
            "schema": "app_data",
            "ownerRole": "batten_guard_owner",
            "personRole": "batten_guard_runner",
            "batchRole": "batten_guard_batch",
            "groupRoles": {},
        },
    )
    if compiled["status"] != "compiled":
        raise ValueError("UMF physical deployment refused")
    bundle = cast(dict[str, Any], compiled["bundle"])
    return [step["sql"] for step in bundle["steps"]]


def tables_digest(steps: list[str]) -> str:
    """The digest of a store's table deployment, kept beside it to judge re-admission."""
    return hashlib.sha256(json.dumps(steps).encode()).hexdigest()


def readmit(data: Path, digest: str, steps: list[str]) -> None:
    """Admit a new prepared release on an initialized store whose tables it leaves as they
    are: the store keeps its rows, and later starts compare against `digest`. A release
    that changes the tables is refused, since a local store has no migrations."""
    installed, tables = data / "prepared.sha256", data / "tables.sha256"
    if not installed.is_file():
        raise ValueError("explicit prepared initialization required; use --init")
    if not tables.is_file():
        raise ValueError("this store records no table digest; initialize a fresh store")
    if tables.read_text() != tables_digest(steps):
        raise ValueError(
            "the new release changes the tables; a local store cannot migrate yet"
        )
    pending = data / "prepared.sha256.new"
    pending.write_text(digest)
    pending.replace(installed)


def _seed(connection: psycopg.Connection[Any], command: PreparedCommand) -> None:
    for record in command.value["seed"]:
        table = sql.Identifier("app_data", record["record"]["element"])
        connection.execute(
            sql.SQL(
                "INSERT INTO {} SELECT * FROM jsonb_populate_recordset(NULL::{}, %s)"
            ).format(table, table),
            (Jsonb(record["rows"]),),
        )


class GuardedPostgres:
    def __init__(self, data: Path, command: PreparedCommand):
        self.data = data
        self.command = command
        self._server: Any = None
        self._uri = ""

    async def initialize(self) -> None:
        await settled(self._initialize)

    async def readmit(self) -> None:
        """Admit this release on the existing store when its tables are unchanged."""
        await settled(
            lambda: readmit(self.data, self.command.digest, _ddl(self.command))
        )

    def _initialize(self) -> None:
        steps = _ddl(self.command)
        self.data.mkdir(parents=True, mode=0o700)
        server = get_server(self.data / "pgdata", cleanup_mode="stop")
        try:
            with psycopg.connect(server.get_uri()) as connection:
                self._install(connection, steps, seed=True)
            (self.data / "tables.sha256").write_text(tables_digest(steps))
            (self.data / "prepared.sha256").write_text(self.command.digest)
        finally:
            server.cleanup()

    def _install(
        self,
        connection: psycopg.Connection[Any],
        steps: list[str],
        *,
        seed: bool,
        adopt_roles: bool = False,
    ) -> None:
        if connection.info.server_version // 10000 != 18:
            raise ValueError("PostgreSQL 18 required")
        create_guard_roles(connection, adopt=adopt_roles)
        connection.execute("CREATE SCHEMA app_data")
        for statement in steps:
            connection.execute(cast(LiteralString, statement))
        if seed:
            _seed(connection, self.command)
        self._grant_mutations(connection)
        connection.execute("CREATE SCHEMA batten_guard")
        connection.execute(
            "CREATE TABLE batten_guard.receipts (key text PRIMARY KEY, binding text NOT NULL, code text, result jsonb)"
        )
        connection.execute("GRANT USAGE ON SCHEMA batten_guard TO batten_guard_runner")
        connection.execute(
            "GRANT SELECT, INSERT ON batten_guard.receipts TO batten_guard_runner"
        )

    def _grant_mutations(self, connection: psycopg.Connection[Any]) -> None:
        connection.execute(
            "REVOKE INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app_data FROM batten_guard_runner"
        )
        connection.execute(
            sql.SQL("GRANT UPDATE ON {} TO batten_guard_runner").format(
                sql.Identifier("app_data", self.command.value["targetTable"])
            )
        )

    async def prepare(self) -> None:
        await settled(self._prepare)

    def _prepare(self) -> None:
        if not (self.data / "prepared.sha256").is_file():
            raise ValueError("explicit prepared initialization required; use --init")
        if (self.data / "prepared.sha256").read_text() != self.command.digest:
            raise ValueError("installed prepared command differs")
        self._server = get_server(self.data / "pgdata", cleanup_mode="stop")
        self._uri = self._server.get_uri()

    async def aclose(self) -> None:
        if self._server is not None:
            await settled(self._server.cleanup)
            self._server = None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        actor = self.command.actors.get(call.actor.subject)
        if actor is None or not set(actor["roles"]).intersection(
            self.command.value["roles"]
        ):
            return OperationOutcome("denied", call.key or "", {}, "FORBIDDEN")
        if (
            call.operation != self.command.operation
            or call.key is None
            or call.phase not in {"invoke", "observe"}
            or not _valid_inputs(dict(call.inputs), self.command.value["inputs"])
        ):
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        return await settled(lambda: self._invoke(call, actor))

    def _invoke(self, call: OperationCall, actor: dict[str, Any]) -> OperationOutcome:
        key = call.key or ""
        binding = hashlib.sha256(
            json.dumps(
                [call.actor.subject, call.operation, dict(call.inputs)],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        try:
            with psycopg.connect(self._uri) as connection:
                connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                connection.execute("SET LOCAL statement_timeout = '25s'")
                connection.execute("SET LOCAL ROLE batten_guard_runner")
                if call.phase == "observe":
                    connection.execute("SET LOCAL transaction_read_only = on")
                else:
                    connection.execute("SELECT pg_advisory_xact_lock(170086)")
                return self._transaction(connection, call, actor, binding)
        except psycopg.Error:
            return OperationOutcome("uncertain", key, {}, "provider_unconfirmed")

    def _transaction(
        self,
        connection: psycopg.Connection[Any],
        call: OperationCall,
        actor: dict[str, Any],
        binding: str,
    ) -> OperationOutcome:
        key = call.key or ""
        prior = connection.execute(
            "SELECT binding, code FROM batten_guard.receipts WHERE key = %s",
            (key,),
        ).fetchone()
        if prior is not None:
            if prior[0] != binding:
                return OperationOutcome("invalid", key, {}, "invocation_conflict")
            return _outcome(key, prior[1], "recovered")
        if call.phase == "observe":
            return OperationOutcome("uncertain", key, {}, "outcome_not_observed")
        result = connection.execute(
            self.command.value["sql"],
            {
                "inputs": Jsonb(dict(call.inputs)),
                "actor": actor["key"],
                "roles": actor["roles"],
            },
        ).fetchone()
        code = _validated_code(result, self.command.value["failureCodes"])
        connection.execute(
            "INSERT INTO batten_guard.receipts (key, binding, code) VALUES (%s, %s, %s)",
            (key, binding, code),
        )
        return _outcome(key, code, "applied")


def _valid_inputs(inputs: dict[str, object], types: dict[str, str]) -> bool:
    if inputs.keys() != types.keys():
        return False
    for name, value in inputs.items():
        if (
            not isinstance(value, str)
            or not value
            or len(value) > 256
            or "\x00" in value
        ):
            return False
        if types[name] == "date" and not _valid_date(value):
            return False
        if types[name] not in {"date", "text"}:
            return False
    return True


def _valid_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _validated_code(result: tuple[Any, ...] | None, declared: list[str]) -> str | None:
    if result is None or len(result) != 2:
        raise psycopg.DataError("invalid prepared outcome")
    code, changed = result
    if code is None and changed is True:
        return None
    if (
        isinstance(code, str)
        and changed is False
        and code in [*declared, "NOT_FOUND", "FORBIDDEN"]
    ):
        return code
    raise psycopg.DataError("invalid prepared outcome")


def _outcome(key: str, code: str | None, phase: str) -> OperationOutcome:
    if code == "FORBIDDEN":
        return OperationOutcome("denied", key, {}, code)
    if code is not None:
        status = "rejected" if phase == "applied" else phase
        return OperationOutcome("precondition_failed", key, {"status": status}, code)
    return OperationOutcome("succeeded", key, {"status": phase})


__all__ = ["GuardedPostgres", "PreparedCommand", "load_prepared"]
