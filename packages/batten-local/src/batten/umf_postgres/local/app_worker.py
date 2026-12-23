"""Transactional adapter for a trusted local application vocabulary worker."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Generator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from subprocess import SubprocessError, run
from typing import Any, cast

import psycopg
from batten.contracts import OperationCall, OperationOutcome
from batten.messaging import Limits
from batten.nodehook import locate
from batten.umf_postgres.hosted import NotConnected
from psycopg import sql
from psycopg.types.json import Jsonb

from . import _effects, _emit, _sets, _snapshot, settled
from ._admission import AdmittedPostgres
from ._effects import Reply, parse_reply
from ._gate import refused_staging
from ._instant import parse_instant
from ._outcome import FAILURES, refused, replayed, result
from ._receipts import admit_issued, capabilities, prune_sync
from ._rowwrite import write_row
from .prepared import PreparedCommand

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


class AppWorkerPostgres(AdmittedPostgres):
    installs_outbox = True  # a hosted worker links the outbox the store migrations made
    bounds_inputs = True
    target = _emit.TARGET

    def __init__(
        self,
        data: Path,
        command: PreparedCommand,
        worker: Path,
        source: Path,
        *,
        allow_ungated_network: bool = False,
    ) -> None:
        super().__init__(data, command)
        self.worker = worker
        self.source = source
        self.node = locate(None, allow_ungated_network=allow_ungated_network)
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
        self.queries = frozenset({"snapshot"})  # and the actions bound as reads
        self.message_limits: Limits | None = (
            None  # the host's bounds; else the defaults
        )

    def _install(
        self,
        connection: psycopg.Connection[Any],
        steps: Sequence[str],
        *,
        seed: bool,
        adopt_roles: bool = False,
    ) -> None:
        super()._install(connection, steps, seed=seed, adopt_roles=adopt_roles)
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
        if self.installs_outbox:
            if self.channels:
                _emit.install(connection, self.channels)
            if seed:
                self._check_snapshot(connection)

    def _verify_profile(self, db: psycopg.Connection[Any]) -> None:
        if db.execute(
            "SELECT to_regclass('batten_guard.receipt_horizon') IS NOT NULL"
        ).fetchone() != (self.multi,):
            raise ValueError("installed worker receipt profile differs")
        if self.channels:
            _emit.verify(db, self.target)

    def _grant_mutations(self, connection: psycopg.Connection[Any]) -> None:
        # The local worker operates only on its dedicated application schema.
        connection.execute(
            "GRANT INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app_data TO batten_guard_runner"
        )

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        if not self._accepts(call):
            return OperationOutcome("denied", call.key or "", {}, "FORBIDDEN")
        read, snapshot = call.operation in self.queries, call.operation == "snapshot"
        if not snapshot and call.operation not in self.command.value["operations"]:
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        if read and (call.phase != "invoke" or (snapshot and call.inputs)):
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        if not read and (not call.key or call.phase not in {"invoke", "observe"}):
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        if self.bounds_inputs and not _snapshot.inputs_fit(call.operation, call.inputs):
            return OperationOutcome("invalid", call.key or "", {}, "inputs_too_large")
        self._loop = asyncio.get_running_loop()
        return await settled(lambda: self._execute_app(call, read))

    def _accepts(self, call: OperationCall) -> bool:
        return call.actor.subject in self.command.actors

    def _identity_input(self, call: OperationCall) -> dict[str, Any]:
        return {"actor": call.actor.subject}

    def _receipt_identity(self, call: OperationCall) -> object:
        return call.actor.subject

    @contextmanager
    def session(self, **options: Any) -> Generator[psycopg.Connection[Any], None, None]:
        with psycopg.connect(self._uri, **options) as connection:
            yield connection

    def _execute_app(self, call: OperationCall, read: bool) -> OperationOutcome:
        key = call.key or ""
        committing = False
        try:
            with self.session(autocommit=True) as connection:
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
                            raise ValueError("a read returned a write")
                        found = result(key, reply.outcome, "snapshot")
                    else:
                        found = self._write(connection, call)
                    committing = True  # a failure now is the COMMIT: unknown
                return found
        except _Rejected as rejected:
            return result(key, {"ok": False, "code": rejected.code}, "applied")
        except NotConnected:
            # Nothing was sent, so a write is not ambiguous.
            return OperationOutcome("unavailable", key, {}, "provider_unconfirmed")
        except (*FAILURES, SubprocessError) as error:
            return refused(
                error, key, multi=self.multi, read=read, committing=committing
            )

    def executor_capabilities(self) -> dict[str, Any]:
        """What this executor guarantees (`umf.actions.tx/2`, CONTRACT-911, on `/2`), for admission."""
        return capabilities(
            self.multi, bool(self.channels), self.retention, self.future_skew
        )

    async def prune(self, dsn: str | None = None) -> int:
        """Delete receipts older than the retention and advance the horizon, in one transaction
        holding the action lock (so admission never runs an invocation whose receipt is gone).
        `dsn` is a login that may delete (a hosted store's owner). Returns the number removed."""
        if dsn is None and not self._uri:
            raise ValueError("prune refused: a hosted store needs its owner's login")
        try:
            return await self._prune(dsn or self._uri)
        except psycopg.Error as error:
            raise ValueError(f"prune refused: {type(error).__name__}") from None

    async def _prune(self, dsn: str) -> int:
        def cutoff(connection: psycopg.Connection[Any]) -> datetime:
            return self._now(connection) - self.retention

        return await settled(lambda: prune_sync(dsn, self.lock_wait_ms, cutoff))

    def _now(self, connection: psycopg.Connection[Any]) -> datetime:
        if self.clock is not None:
            return self.clock()
        row = connection.execute("SELECT clock_timestamp()").fetchone()
        assert row is not None
        return cast(datetime, row[0])

    def _admit_issued(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> OperationOutcome | None:
        return admit_issued(
            connection, call, self._now(connection), self.retention, self.future_skew
        )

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
            self._check_write_size(connection, reply)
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
                self._check_write_size(connection, reply)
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
                issued_at=self._issued(call).isoformat(),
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

    def _check_snapshot(self, db: psycopg.Connection[Any]) -> None:
        _snapshot.check(db, self.records.values(), self.command.actors)

    def _check_write_size(self, db: psycopg.Connection[Any], reply: Reply) -> None:
        if not self.installs_outbox or not reply.effects:
            return
        # Count all rows, including those hidden by the runner's access policies.
        db.execute("RESET ROLE")
        try:
            self._check_snapshot(db)
        except _snapshot.SnapshotLimit:
            raise _Rejected("STORE_LIMIT_EXCEEDED", None, "effect") from None
        db.execute("SET LOCAL ROLE batten_guard_runner")

    def _argv(self) -> list[str]:
        reads = [f"--allow-fs-read={path}" for path in (self.worker, self.source)]
        if any("," in read[len("--allow-fs-read=") :] for read in reads):
            raise ValueError("prepared worker path contains a comma")
        return [self.node.executable, "--permission", *reads, str(self.worker)]

    def _evaluate(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> Reply:
        inputs = _snapshot.payload(
            connection,
            self.records.values(),
            {
                **self._identity_input(call),
                "operation": call.operation,
                "inputs": dict(call.inputs),
            },
        )
        child = run(
            [*self._argv(), str(self.source)],
            input=inputs,
            capture_output=True,
            check=True,
            timeout=20,
            env={},
            cwd=self.worker.parent,
        )
        if len(child.stdout) > _snapshot.MAX_MESSAGE:
            raise ValueError("prepared worker result exceeds limit")
        return parse_reply(
            json.loads(child.stdout),
            self.records,
            multi=self.multi,
            channels=self.channels,
            snapshot=call.operation in self.queries,
        )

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
