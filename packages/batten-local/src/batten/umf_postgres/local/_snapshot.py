import json
from collections.abc import Iterable, Mapping
from typing import Any

import psycopg
from psycopg import sql

MAX_MESSAGE = 4 * 1024 * 1024
MAX_ROWS = 1000
INPUT_RESERVE = 64 * 1024


class SnapshotLimit(ValueError):
    pass


def payload(
    db: psycopg.Connection[Any],
    records: Iterable[Mapping[str, Any]],
    call: Mapping[str, Any],
) -> bytes:
    tables = []
    for record in records:
        result = db.execute(
            sql.SQL("SELECT to_jsonb(t) FROM {} t ORDER BY {} LIMIT %s").format(
                sql.Identifier("app_data", record["id"]), sql.Identifier(record["key"])
            ),
            (MAX_ROWS + 1,),
        ).fetchall()
        if len(result) > MAX_ROWS:
            raise SnapshotLimit(f"{record['id']}: local worker table limit exceeded")
        tables.append({"record": record["id"], "rows": [row[0] for row in result]})
    raw = json.dumps({**call, "records": tables}).encode()
    if len(raw) > MAX_MESSAGE:
        raise SnapshotLimit("prepared worker inputs exceed limit")
    return raw


def inputs_fit(operation: str, inputs: Mapping[str, object]) -> bool:
    encoded = json.dumps({"operation": operation, "inputs": dict(inputs)}).encode()
    return len(encoded) <= INPUT_RESERVE


def check(
    db: psycopg.Connection[Any],
    records: Iterable[Mapping[str, Any]],
    actors: Iterable[str],
) -> None:
    actor = max(actors, key=lambda name: len(json.dumps(name)), default="")
    snapshot = payload(
        db, records, {"actor": actor, "operation": "snapshot", "inputs": {}}
    )
    if len(snapshot) > MAX_MESSAGE - INPUT_RESERVE:
        raise SnapshotLimit(
            "prepared worker inputs exceed limit with 64 KiB reserved for operation inputs"
        )
