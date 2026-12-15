"""What the Databricks host hands the worker so emitted messages are checked and bounded."""

from __future__ import annotations

from batten.hosting.databricks._capabilities import MessagingOperator
from batten.hosting.databricks._composition import bind_staging
from batten.messaging import Limits
from batten.messaging.codecs import JsonUtf8Codec
from batten.umf_postgres.local.app_worker import AppWorkerPostgres


async def granted(resource: str) -> str:
    return "approved"


def test_the_worker_gets_the_stage_gate_and_the_operators_message_limits() -> None:
    worker = AppWorkerPostgres.__new__(AppWorkerPostgres)
    worker.stage_gate, worker.message_limits = None, None
    bounds = Limits(max_payload_bytes=64)
    operator = MessagingOperator({"json": JsonUtf8Codec()}, frozenset(), bounds)
    bind_staging(worker, granted, operator)
    assert worker.stage_gate is granted
    assert worker.message_limits is bounds


def test_without_an_operator_the_defaults_stand_and_other_providers_are_untouched() -> (
    None
):
    worker = AppWorkerPostgres.__new__(AppWorkerPostgres)
    worker.stage_gate, worker.message_limits = None, None
    bind_staging(worker, granted, None)
    assert (worker.stage_gate, worker.message_limits) == (granted, None)
    other = object()
    bind_staging(other, granted, None)  # not a prepared worker: nothing to bind
