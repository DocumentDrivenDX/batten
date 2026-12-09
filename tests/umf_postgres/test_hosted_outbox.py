"""The hosted worker stages into the stores outbox that consumers read (integration tier)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.contracts import OperationCall
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local import _emit
from batten.umf_postgres.local._effects import Reply, parse_reply
from batten.umf_postgres.local.app_worker import MULTI_FORMAT
from batten.umf_postgres.local.hosted_worker import HostedWorkerPostgres
from batten.umf_postgres.local.prepared import PreparedCommand
from test_multirow import (
    CHANNELS,
    EMIT,
    NOW,
    RECORDS,
    SCHEMA,
    SUBMIT,
    call,
    reply,
    sent,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("node") is None, reason="needs a Node executable"),
]


def local(dsn: str) -> HostedConnection:
    """A runtime connection to the local test cluster: the TLS check sees a placeholder."""
    return HostedConnection(
        "host=db.test dbname=app sslmode=verify-full",
        opener=lambda _info, **options: psycopg.connect(dsn, **options),
    )


class ScriptedHosted(HostedWorkerPostgres):
    raw: dict[str, Any]
    runs = 0

    def _evaluate(self, connection: Any, call: OperationCall) -> Reply:
        self.runs += 1
        return parse_reply(
            self.raw, self.records, multi=self.multi, channels=self.channels
        )


async def test_the_hosted_worker_stages_into_the_stores_outbox_where_consumers_read(
    store_database: str, pg_server: Any, tmp_path: Path
) -> None:
    from batten.messaging import Limits, Requirement
    from batten.postgres import ConnectionSource, SourceSettings
    from batten.postgres.messaging import PostgresMessageStore, StageTarget
    from pgsupport import COMPONENTS
    from pgsupport import SCHEMA as STORE_SCHEMA

    name = store_database.split("dbname=")[-1].split()[0]
    admin = pg_server.conninfo("postgres", name)
    wanted = Requirement(
        "timesheets",
        "topic",
        ("audit", "billing"),
        ("json",),
        frozenset({"publish", "receive", "ack"}),
        frozenset({"fanout"}),
    )
    source = ConnectionSource(SourceSettings(store_database, STORE_SCHEMA, max_size=2))
    try:
        await source.prepare(COMPONENTS)
        consumer = PostgresMessageStore(source, "release-1")
        await consumer.provision([wanted])
        with psycopg.connect(admin, autocommit=True) as db:
            db.execute(
                "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles"
                " WHERE rolname = 'batten_guard_runner') THEN"
                " CREATE ROLE batten_guard_runner NOLOGIN; END IF; END $$"
            )
            db.execute(SCHEMA)
        value = {
            "format": MULTI_FORMAT,
            "records": RECORDS,
            "operations": ["submit"],
            "actors": [],
            "channels": CHANNELS,
        }
        command = PreparedCommand("0" * 64, value)
        people = {"ana": {"id": "ana", "key": "ana", "roles": []}}
        with pytest.raises(ValueError, match="stores schema"):
            ScriptedHosted(
                tmp_path / "w.mjs", tmp_path / "s.json", command, local(admin), people
            )
        app = ScriptedHosted(
            tmp_path / "w.mjs",
            tmp_path / "s.json",
            command,
            local(admin),
            people,
            StageTarget(STORE_SCHEMA, "release-1"),
        )
        app.clock = lambda: NOW
        with psycopg.connect(admin) as db, pytest.raises(ValueError, match="installed"):
            _emit.verify(db, app.target)  # not linked yet
        app.link_outbox(admin)
        with psycopg.connect(admin) as db:
            _emit.verify(db, app.target)
        app.raw = reply(SUBMIT[:1], [EMIT])
        done = await app.invoke(call())
        assert done.status == "succeeded"
        (published,) = sent(done)
        got = await consumer.receive(wanted, "audit", 5, 0, 5000, Limits())
        assert [d.message.message_id for d in got] == [published["message_id"]]
    finally:
        await source.aclose()
