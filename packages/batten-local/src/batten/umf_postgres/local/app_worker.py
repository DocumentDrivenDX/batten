"""Transactional adapter for a trusted local application vocabulary worker."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from subprocess import SubprocessError, run
from typing import Any, cast

import psycopg
from batten.contracts import OperationCall, OperationOutcome
from batten.umf_postgres.hosted import NotConnected
from psycopg import sql
from psycopg.types.json import Jsonb

from . import settled
from .prepared import GuardedPostgres, PreparedCommand

_MAX_MESSAGE = 4 * 1024 * 1024
LOCK_WAIT_MS = 20_000  # how long a write waits for its turn on the store's lock


class AppWorkerPostgres(GuardedPostgres):
    def __init__(
        self, data: Path, command: PreparedCommand, worker: Path, source: Path
    ) -> None:
        super().__init__(data, command)
        self.worker = worker
        self.source = source
        node = shutil.which("node")
        if node is None:
            raise ValueError(
                "a local Node executable is required for this prepared profile"
            )
        self.node = node
        self.records: dict[str, dict[str, Any]] = {
            record["id"]: record for record in command.value["records"]
        }

    def _grant_mutations(self, connection: psycopg.Connection[Any]) -> None:
        # The local worker operates only on its dedicated application schema.
        connection.execute(
            "GRANT INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app_data TO batten_guard_runner"
        )

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        if not self._accepts(call):
            return OperationOutcome("denied", call.key or "", {}, "FORBIDDEN")
        read = call.operation == "snapshot"
        if not read and call.operation not in self.command.value["operations"]:
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        if read and (call.phase != "invoke" or call.inputs):
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        if not read and (not call.key or call.phase not in {"invoke", "observe"}):
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        return await settled(lambda: self._execute_app(call, read))

    def _accepts(self, call: OperationCall) -> bool:
        return call.actor.subject in self.command.actors

    def _identity_input(self, call: OperationCall) -> dict[str, Any]:
        return {"actor": call.actor.subject}

    def _receipt_identity(self, call: OperationCall) -> object:
        return call.actor.subject

    @contextmanager
    def _session(
        self, *, autocommit: bool = False
    ) -> Generator[psycopg.Connection[Any], None, None]:
        with psycopg.connect(self._uri, autocommit=autocommit) as connection:
            yield connection

    def _execute_app(self, call: OperationCall, read: bool) -> OperationOutcome:
        key = call.key or ""
        try:
            with self._session(autocommit=True) as connection:
                if not read and call.phase != "observe":
                    # Before any snapshot exists: a SERIALIZABLE transaction that waits
                    # for this lock after its first query would work from a snapshot
                    # older than the writer it waited for, and be aborted (40001).
                    connection.execute(
                        sql.SQL("SET statement_timeout = {}").format(
                            sql.Literal(LOCK_WAIT_MS)
                        )
                    )
                    connection.execute("SELECT pg_advisory_lock(170086)")
                with connection.transaction():
                    connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                    connection.execute("SET LOCAL statement_timeout = '20s'")
                    connection.execute("SET LOCAL ROLE batten_guard_runner")
                    if read or call.phase == "observe":
                        connection.execute("SET LOCAL transaction_read_only = on")
                    if read:
                        outcome, effects = self._evaluate(connection, call)
                        if effects:
                            raise ValueError("snapshot returned a write")
                        return _result(key, outcome, "snapshot")
                    return self._write(connection, call)
        except NotConnected:
            # Nothing was sent, so a write is not ambiguous.
            return OperationOutcome("unavailable", key, {}, "provider_unconfirmed")
        except (
            psycopg.errors.ForeignKeyViolation,
            psycopg.errors.UniqueViolation,
        ) as e:
            code = (
                "FOREIGN_KEY"
                if isinstance(e, psycopg.errors.ForeignKeyViolation)
                else "DUPLICATE_KEY"
            )
            return OperationOutcome("precondition_failed", key, {}, code)
        except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
            # PostgreSQL rolled the transaction back (also when the failure is the
            # COMMIT): nothing was written, so the caller may retry.
            return OperationOutcome("unavailable", key, {}, "serialization_failure")
        except (
            ValueError,
            KeyError,
            OSError,
            psycopg.Error,
            SubprocessError,
        ):
            status = "unavailable" if read else "uncertain"
            return OperationOutcome(status, key, {}, "provider_unconfirmed")

    def _write(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> OperationOutcome:
        key = call.key or ""
        binding = hashlib.sha256(
            json.dumps(
                [self._receipt_identity(call), call.operation, dict(call.inputs)],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        prior = connection.execute(
            "SELECT binding, result FROM batten_guard.receipts WHERE key = %s",
            (key,),
        ).fetchone()
        if prior is not None:
            if prior[0] != binding:
                return OperationOutcome("invalid", key, {}, "invocation_conflict")
            return _result(key, prior[1], "recovered")
        if call.phase == "observe":
            return OperationOutcome("uncertain", key, {}, "outcome_not_observed")
        outcome, effects = self._evaluate(connection, call)
        if len(effects) != int(outcome["ok"] is True):
            raise ValueError("unexpected action effect count")
        response = _result(key, outcome, "applied")
        for effect in effects:
            self._apply(connection, effect)
        connection.execute(
            "INSERT INTO batten_guard.receipts (key, binding, result) VALUES (%s, %s, %s)",
            (key, binding, Jsonb(outcome)),
        )
        return response

    def _evaluate(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        inputs = json.dumps({
            **self._identity_input(call),
            "operation": call.operation,
            "inputs": dict(call.inputs),
            "records": self._rows(connection),
        }).encode()
        if len(inputs) > _MAX_MESSAGE:
            raise ValueError("prepared worker inputs exceed limit")
        child = run(
            [self.node, str(self.worker), str(self.source)],
            input=inputs,
            capture_output=True,
            check=True,
            timeout=20,
            env={},
        )
        if len(child.stdout) > _MAX_MESSAGE:
            raise ValueError("prepared worker result exceeds limit")
        reply = json.loads(child.stdout)
        return reply["outcome"], reply["effects"]

    def _rows(self, connection: psycopg.Connection[Any]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for record in self.records.values():
            table = sql.Identifier("app_data", record["id"])
            key = sql.Identifier(record["key"])
            result = connection.execute(
                sql.SQL("SELECT to_jsonb(t) FROM {} t ORDER BY {} LIMIT 1001").format(
                    table, key
                ),
            ).fetchall()
            if len(result) > 1000:
                raise ValueError("local worker table limit exceeded")
            rows.append({"record": record["id"], "rows": [row[0] for row in result]})
        return rows

    def _apply(
        self, connection: psycopg.Connection[Any], effect: dict[str, Any]
    ) -> None:
        record = self.records[effect["record"]]
        table = sql.Identifier("app_data", record["id"])
        key = sql.Identifier(record["key"])
        kind = effect["kind"]
        if kind == "delete":
            result = connection.execute(
                sql.SQL("DELETE FROM {} WHERE {} = %s").format(table, key),
                (effect["key"],),
            )
        else:
            result = _write_row(connection, record, table, key, effect)
        if result.rowcount != 1:
            raise ValueError("prepared effect did not change exactly one row")


def _write_row(
    connection: psycopg.Connection[Any],
    record: dict[str, Any],
    table: sql.Identifier,
    key: sql.Identifier,
    effect: dict[str, Any],
) -> psycopg.Cursor[Any]:
    fields = cast(dict[str, Any], effect["values"])
    if not fields or not fields.keys() <= set(record["fields"]):
        raise ValueError("unexpected prepared effect fields")
    if effect["kind"] == "insert":
        statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            table,
            sql.SQL(", ").join(map(sql.Identifier, fields)),
            sql.SQL(", ").join(sql.Placeholder() for _ in fields),
        )
        return connection.execute(statement, tuple(fields.values()))
    if effect["kind"] != "update" or record["key"] in fields:
        raise ValueError("unsupported prepared effect")
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(field)) for field in fields
    )
    statement = sql.SQL("UPDATE {} SET {} WHERE {} = %s").format(
        table, assignments, key
    )
    return connection.execute(statement, (*fields.values(), effect["key"]))


def _result(key: str, outcome: dict[str, Any], phase: str) -> OperationOutcome:
    if outcome["ok"] is True:
        return OperationOutcome("succeeded", key, {**outcome, "status": phase})
    code = outcome.get("code")
    if outcome["ok"] is not False or not isinstance(code, str):
        raise ValueError("worker did not return a bounded outcome")
    status = "denied" if code in {"FORBIDDEN", "NOT_FOUND"} else "precondition_failed"
    marker = "rejected" if phase == "applied" else phase
    return OperationOutcome(status, key, {**outcome, "status": marker}, code)


__all__ = ["AppWorkerPostgres"]
