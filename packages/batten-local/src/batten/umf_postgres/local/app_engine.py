"""An application's own logic, worked out in the host's process (SD-050)."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from threading import Timer
from typing import Any, Protocol

import psycopg
from batten.contracts import OperationCall
from psycopg import sql

from . import _snapshot
from ._app_store import MULTI_FORMAT, AppPostgres
from ._effects import Reply, parse_reply
from .prepared import PreparedCommand

LOG = logging.getLogger("batten.umf_postgres.local.app_engine")


@dataclass(frozen=True)
class AppCall:
    """One call, with the rows it is decided on."""

    operation: str
    """An action the release declares, or a read: `snapshot`."""
    person: Mapping[str, Any]
    """Who calls: `id`, `name`, `key` and `roles`, as the host established them."""
    inputs: Mapping[str, Any]
    """What the caller sent. The host has bounded its size, not checked its meaning."""
    records: Mapping[str, Sequence[dict[str, Any]]]
    """Every row of every record, by record id, as read in this call's transaction. Times are in UTC."""
    now: str
    """The transaction's time, in UTC."""


@dataclass(frozen=True)
class AppAnswer:
    """What the call comes to. The host checks it, then applies all of it or none of it."""

    outcome: Mapping[str, Any]
    """`ok`, and `code` on a refusal; other members reach the caller."""
    effects: Sequence[Mapping[str, Any]] = ()
    """Row changes in order, in the shapes of SD-006 section 3."""
    messages: Sequence[Mapping[str, Any]] = field(default=())
    """Messages to stage on the release's declared channels."""


class AppEngine(Protocol):
    """Decides what a call comes to. It holds no connection and changes nothing itself.

    An answer that takes longer than `AppEnginePostgres.engine_ms` is not applied.
    """

    def answer(self, call: AppCall) -> AppAnswer: ...


class AppEnginePostgres(AppPostgres):
    """An application's store whose logic is an engine in this process, with no worker."""

    def __init__(self, data: Path, command: PreparedCommand, engine: AppEngine) -> None:
        super().__init__(data, command)
        if not self.multi:
            raise ValueError(f"an app engine needs a {MULTI_FORMAT} release")
        self.engine = engine
        self.engine_ms = 10_000
        """How long an answer may take. Then PostgreSQL ends the call's transaction, which frees the
        write lock. Under `lock_wait_ms`, so that calls already waiting still go through."""

    def _overdue(self, operation: str) -> None:
        LOG.error(
            "the app engine has not answered %s in %s ms: its transaction is ended and nothing of it"
            " is applied. If it never answers, it keeps one of the host's calls until a restart",
            operation,
            self.engine_ms,
        )

    def _evaluate(
        self, connection: psycopg.Connection[Any], call: OperationCall
    ) -> Reply:
        connection.execute("SET LOCAL timezone = 'UTC'")
        read = json.loads(_snapshot.payload(connection, self.records.values(), {}))
        given = AppCall(
            call.operation,
            self.command.actors[call.actor.subject],
            dict(call.inputs),
            {table["record"]: table["rows"] for table in read["records"]},
            self._now(connection).astimezone(UTC).isoformat(),
        )
        # The transaction is idle while the engine works, so PostgreSQL can end it where Python can't.
        connection.execute(
            sql.SQL("SET LOCAL idle_in_transaction_session_timeout = {}").format(
                sql.Literal(self.engine_ms)
            )
        )
        overdue = Timer(self.engine_ms / 1000, self._overdue, (call.operation,))
        overdue.daemon = True
        overdue.start()
        try:
            answer = self.engine.answer(given)
            raw = json.dumps({
                "outcome": dict(answer.outcome),
                "effects": [dict(effect) for effect in answer.effects],
                "messages": [dict(message) for message in answer.messages],
            })
        except Exception as error:
            LOG.exception("the app engine failed on %s", call.operation)
            raise ValueError("the app engine failed") from error
        finally:
            overdue.cancel()
        if len(raw.encode()) > _snapshot.MAX_MESSAGE:
            raise ValueError("the app engine's answer exceeds the limit")
        return parse_reply(
            json.loads(raw),
            self.records,
            multi=True,
            channels=self.channels,
            snapshot=call.operation in self.queries,
        )


__all__ = ["AppAnswer", "AppCall", "AppEngine", "AppEnginePostgres", "AppPostgres"]
