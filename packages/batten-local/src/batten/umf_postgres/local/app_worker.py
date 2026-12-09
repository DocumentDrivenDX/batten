"""Transactional adapter for a trusted local application vocabulary worker."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from subprocess import SubprocessError, run
from typing import Any, cast

import psycopg
from batten.contracts import OperationCall, OperationOutcome
from batten.messaging import Limits
from psycopg import sql
from psycopg.types.json import Jsonb

from . import _effects, _emit, _sets, settled
from ._effects import Reply, parse_reply
from ._gate import refused_staging
from ._instant import parse_instant
from ._outcome import refused, replayed, result
from ._rowwrite import write_row
from .prepared import GuardedPostgres, PreparedCommand

_MAX_MESSAGE = 4 * 1024 * 1024
MULTI_FORMAT = "umf.app.local-postgres/2"
RETENTION_MS = 86_400_000
FUTURE_SKEW_MS = 300_000


class _Rejected(Exception):
    """A business rejection the keyed receipt records (CONTRACT-911)."""

    def __init__(
        self, code: str, index: int | None, phase: str, effect: str | None = None
    ) -> None:
        super().__init__(code)
        self.code, self.index, self.phase, self.effect = code, index, phase, effect


class AppWorkerPostgres(GuardedPostgres):
    installs_outbox = True  # a hosted worker links the outbox the store migrations made
    target = _emit.TARGET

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
        # The use-time `messaging/stage/<resource>` check; None passes (no ledger bound).
        self.stage_gate: Callable[[str], Awaitable[str]] | None = None
        self.gate_timeout = 5.0
        self.lock_wait_ms = 20_000
        self._loop: asyncio.AbstractEventLoop | None = None
        self.records: dict[str, dict[str, Any]] = {
            record["id"]: record for record in command.value["records"]
        }
        # Profile /2 applies an ordered list of effects (and messages) in one transaction.
        self.multi = command.value.get("format") == MULTI_FORMAT
        # Channels the worker may emit to; staging needs the outbox installed beside app_data.
        self.channels: dict[str, dict[str, Any]] = (
            dict(command.value.get("channels", {})) if self.multi else {}
        )
        _emit.requirements(
            self.channels
        )  # refuse a channel the messaging contract refuses
        self.retention = timedelta(
            milliseconds=command.value.get("retention_ms", RETENTION_MS)
        )
        self.future_skew = timedelta(
            milliseconds=command.value.get("future_skew_ms", FUTURE_SKEW_MS)
        )
        self.stage_limits = _emit.StageLimits(
            command.value.get("max_messages_per_action", 100),
            command.value.get("max_bytes_per_action", 1_048_576),
        )
        self.clock: Callable[[], datetime] | None = None  # tests; else the database's
        self.message_limits: Limits | None = (
            None  # the host's bounds; else the defaults
        )

    def _install(
        self, connection: psycopg.Connection[Any], steps: list[str], *, seed: bool
    ) -> None:
        super()._install(connection, steps, seed=seed)
        if self.multi:
            connection.execute(
                "ALTER TABLE batten_guard.receipts ADD COLUMN issued_at timestamptz"
            )
            connection.execute(
                "CREATE TABLE batten_guard.receipt_horizon (id boolean PRIMARY KEY"
                " DEFAULT TRUE CHECK (id), horizon timestamptz NOT NULL)"
            )
            connection.execute(
                "INSERT INTO batten_guard.receipt_horizon (horizon) VALUES ('epoch')"
            )
            connection.execute(
                "GRANT SELECT ON batten_guard.receipt_horizon TO batten_guard_runner"
            )
        if self.channels and self.installs_outbox:
            _emit.install(connection, self.channels)

    def _prepare(self) -> None:
        super()._prepare()
        if self.channels:
            with psycopg.connect(self._uri) as connection:
                _emit.verify(connection, self.target)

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
        self._loop = asyncio.get_running_loop()
        return await settled(lambda: self._execute_app(call, read))

    def _accepts(self, call: OperationCall) -> bool:
        return call.actor.subject in self.command.actors

    def _identity_input(self, call: OperationCall) -> dict[str, Any]:
        return {"actor": call.actor.subject}

    def _receipt_identity(self, call: OperationCall) -> object:
        return call.actor.subject

    def _execute_app(self, call: OperationCall, read: bool) -> OperationOutcome:
        key = call.key or ""
        committing = False
        try:
            with psycopg.connect(self._uri, autocommit=True) as connection:
                if not read and call.phase != "observe":
                    # Before any snapshot exists: a SERIALIZABLE transaction that waits for
                    # this lock after its first query would work from a stale snapshot.
                    connection.execute(
                        sql.SQL("SET statement_timeout = {}").format(
                            sql.Literal(self.lock_wait_ms)
                        )
                    )
                    connection.execute("SELECT pg_advisory_lock(170086)")
                with connection.transaction():
                    connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                    connection.execute("SET LOCAL statement_timeout = '20s'")
                    connection.execute("SET LOCAL ROLE batten_guard_runner")
                    if self.multi:
                        # Every name the worker's SQL uses is schema-qualified.
                        connection.execute("SET LOCAL search_path = pg_catalog")
                    if read or call.phase == "observe":
                        connection.execute("SET LOCAL transaction_read_only = on")
                    if read:
                        reply = self._evaluate(connection, call)
                        if reply.effects or reply.messages:
                            raise ValueError("snapshot returned a write")
                        found = result(key, reply.outcome, "snapshot")
                    else:
                        found = self._write(connection, call)
                    committing = (
                        True  # what fails from here is the COMMIT: outcome unknown
                    )
                return found
        except (ValueError, KeyError, OSError, SubprocessError, psycopg.Error) as error:
            return refused(
                error, key, multi=self.multi, read=read, committing=committing
            )

    def executor_capabilities(self) -> dict[str, Any]:
        """What this executor guarantees (`umf.actions.tx/2`, CONTRACT-911), for admission.

        Actions run in one `SERIALIZABLE` transaction under a global advisory lock. The worker
        starts from a snapshot, selector effects are evaluated in the database at their
        position, and predicate reads are protected by serializable isolation."""
        return {
            "protocol": "umf.actions.tx/2",
            "isolation": "serializable",
            "evaluation": "external-snapshot",
            "predicate_protection": "predicate",
            "profiles": [
                "umf.actions.tx/2",
                *(["umf.actions.sets/1"] if self.multi else []),
                *(["umf.actions.emit/1"] if self.channels else []),
            ],
            "retention_ms": int(self.retention.total_seconds() * 1000),
            "future_skew_ms": int(self.future_skew.total_seconds() * 1000),
            "supports_step": True,
        }

    async def prune(self, dsn: str | None = None) -> int:
        """Delete receipts older than the retention window and advance the horizon with them.

        Both happen in one transaction that holds the action lock, so admission cannot run an
        expired invocation whose receipt is gone. `dsn` is a login that may delete (the schema
        owner on a hosted store); the default is the worker's own. Returns the receipts removed."""
        return await settled(lambda: self._prune(dsn or self._uri))

    def _prune(self, uri: str) -> int:
        with psycopg.connect(uri) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(170086)")
            cutoff = self._now(connection) - self.retention
            connection.execute(
                "UPDATE batten_guard.receipt_horizon SET horizon = GREATEST(horizon, %s)",
                (cutoff,),
            )
            removed = connection.execute(
                "DELETE FROM batten_guard.receipts WHERE issued_at < %s", (cutoff,)
            )
            return removed.rowcount

    def _now(self, connection: psycopg.Connection[Any]) -> datetime:
        if self.clock is not None:
            return self.clock()
        row = connection.execute("SELECT clock_timestamp()").fetchone()
        assert row is not None
        return cast(datetime, row[0])

    def _admit_issued(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> OperationOutcome | None:
        """Refuse a missing, malformed, future or expired `issued_at` before any receipt is read."""
        key = call.key or ""
        issued = parse_instant(call.issued_at or "")
        if issued is None:
            return OperationOutcome("invalid", key, {}, "invalid")
        now = self._now(connection)
        if issued > now + self.future_skew:
            return OperationOutcome("invalid", key, {}, "invalid")
        row = connection.execute(
            "SELECT horizon FROM batten_guard.receipt_horizon"
        ).fetchone()
        floor = now - self.retention
        if row is not None and row[0] > floor:
            floor = row[0]
        if issued < floor:
            return OperationOutcome("invalid", key, {}, "receipt_expired")
        return None

    def _write(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> OperationOutcome:
        key = call.key or ""
        if self.multi and (early := self._early(connection, call)):
            return early
        binding = hashlib.sha256(
            json.dumps(
                [
                    self._receipt_identity(call),
                    call.operation,
                    dict(call.inputs),
                    *([self._issued(call).isoformat()] if self.multi else []),
                    *([call.cursor] if call.cursor is not None else []),
                ],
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
            if self.multi:
                return replayed(key, prior[1])
            return result(key, prior[1], "recovered")
        if call.phase == "observe":
            return OperationOutcome("uncertain", key, {}, "outcome_not_observed")
        return self._commit(connection, call, binding)

    def _commit(
        self, connection: psycopg.Connection[Any], call: OperationCall, binding: str
    ) -> OperationOutcome:
        key = call.key or ""
        reply = self._evaluate(connection, call)
        if reply.messages and not self.channels:
            raise ValueError("this prepared command declares no channels")
        if not self.multi:
            for effect in reply.effects:
                self._apply(connection, effect)
            response = result(key, reply.outcome, "applied")
            connection.execute(
                "INSERT INTO batten_guard.receipts (key, binding, result) VALUES (%s, %s, %s)",
                (key, binding, Jsonb(reply.outcome)),
            )
            return response
        steps = any(e.get("on_limit") == "step" for e in reply.effects)
        if call.cursor is not None and not steps:
            return OperationOutcome(
                "invalid", key, {}, "invalid"
            )  # nothing to continue
        if refused := refused_staging(
            self.stage_gate, self._loop, self.gate_timeout, self.channels, key, reply
        ):
            return refused
        applied: dict[str, Any] = {"effects": len(reply.effects), "messages": []}
        outcome = reply.outcome
        try:
            # A savepoint isolates the business work, so a recognised rejection rolls back
            # here and its receipt still commits.
            with connection.transaction():
                applied["messages"], step = self._apply_all(connection, call, reply)
                if step is not None:
                    applied["step"] = step
        except _Rejected as rejected:
            outcome = {
                "ok": False,
                "code": rejected.code,
                "phase": rejected.phase,
                **({"index": rejected.index} if rejected.index is not None else {}),
                **({"effect": rejected.effect} if rejected.effect else {}),
            }
            applied = {"effects": 0, "messages": []}
        response = result(key, outcome, "applied", applied)
        connection.execute(
            "INSERT INTO batten_guard.receipts (key, binding, result, issued_at)"
            " VALUES (%s, %s, %s, %s)",
            (
                key,
                binding,
                Jsonb({
                    "v": 2,
                    **applied,
                    "outcome": outcome,
                    "scope": self._scope(call),
                }),
                self._issued(call),
            ),
        )
        return response

    def _early(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> OperationOutcome | None:
        """A refusal of `issued_at`, else (for a lookup) the retained outcome."""
        refused = self._admit_issued(connection, call)
        if refused is None and call.phase == "observe":
            return self._lookup(connection, call)
        return refused

    def _scope(self, call: OperationCall) -> str:
        """Who and what a receipt belongs to, so a lookup needs no inputs (CONTRACT-911)."""
        text = json.dumps([self._receipt_identity(call), call.operation])
        return hashlib.sha256(text.encode()).hexdigest()

    def _lookup(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> OperationOutcome:
        """`tx/2` lookup: the retained outcome of this principal's keyed invocation, never a run."""
        key = call.key or ""
        if call.inputs or call.cursor is not None:
            return OperationOutcome("invalid", key, {}, "invalid")
        row = connection.execute(
            "SELECT result, issued_at FROM batten_guard.receipts WHERE key = %s", (key,)
        ).fetchone()
        if row is None:
            return OperationOutcome("not_found", key, {}, "not_found")
        if row[0].get("scope") != self._scope(call) or row[1] != self._issued(call):
            return OperationOutcome("invalid", key, {}, "invocation_conflict")
        return replayed(key, row[0])

    def _issued(self, call: OperationCall) -> datetime:
        found = parse_instant(call.issued_at or "")
        assert found is not None  # admitted by `_admit_issued`
        return found

    def _apply_all(
        self, connection: psycopg.Connection[Any], call: OperationCall, reply: Reply
    ) -> tuple[list[dict[str, str]], dict[str, Any] | None]:
        step: dict[str, Any] | None = None
        for index, effect in enumerate(reply.effects):
            try:
                if effect["kind"] in _effects.SELECTING or "where" in effect:
                    step = (
                        _sets.run(
                            connection,
                            self.records[effect["record"]],
                            effect,
                            call.cursor,
                        )
                        or step
                    )
                else:
                    self._apply(connection, effect)
            except _sets.Rejected as refused:
                raise _Rejected(
                    refused.code, index, "effect", effect.get("id")
                ) from None
            except psycopg.errors.ForeignKeyViolation:
                raise _Rejected("FOREIGN_KEY", index, "effect") from None
            except psycopg.errors.UniqueViolation:
                raise _Rejected("DUPLICATE_KEY", index, "effect") from None
        try:
            published = _emit.stage_all(
                connection,
                self.channels,
                reply.messages,
                operation=call.operation,
                actor=call.actor.subject,
                key=call.key or "",
                issued_at=call.issued_at or "",
                limits=self.stage_limits,
                message_limits=self.message_limits or Limits(),
                target=self.target,
            )
        except _emit.StageRejected as over:
            # Position in the reply: effects first, then messages in order.
            raise _Rejected(
                "MESSAGE_LIMIT", len(reply.effects) + over.ordinal, "effect"
            ) from None
        try:
            # Deferrable constraints are checked here, inside the transaction, so a
            # violation is a rejection and never an unknown commit.
            connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
        except psycopg.errors.ForeignKeyViolation:
            raise _Rejected("FOREIGN_KEY", None, "constraint-check") from None
        except psycopg.errors.UniqueViolation:
            raise _Rejected("DUPLICATE_KEY", None, "constraint-check") from None
        return published, step

    def _evaluate(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> Reply:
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
        return parse_reply(
            json.loads(child.stdout),
            self.records,
            multi=self.multi,
            channels=self.channels,
        )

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
            result = write_row(connection, record, table, key, effect)
        if result.rowcount != 1:
            raise ValueError("prepared effect did not change exactly one row")


__all__ = ["AppWorkerPostgres"]
