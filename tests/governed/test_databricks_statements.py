"""Slow statements, cancelled statements and chunked results on a fabricated statement API."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from batten.governed import GovernedError, Insert, NamedRead, Operation, Select
from batten.governed.databricks import DatabricksSql, _run

TABLE = "main.sales.invoices"
READ = Select(TABLE, ("id",), limit=5)
WRITE = Insert(TABLE, {"id": "inv-1"})


class SdkError(Exception):
    def __init__(self, code: str = "") -> None:
        super().__init__(code)
        self.error_code = code


def reply(
    state: str, rows: Any = None, following: int | None = None, **error: str
) -> Any:
    column = SimpleNamespace(name="id", type_name="STRING")
    return SimpleNamespace(
        statement_id="s-1",
        status=SimpleNamespace(
            state=SimpleNamespace(value=state),
            error=SimpleNamespace(**error) if error else None,
        ),
        result=SimpleNamespace(data_array=rows, next_chunk_index=following),
        manifest=SimpleNamespace(schema=SimpleNamespace(columns=[column])),
    )


class Api:
    """`execute_statement` answers with `first`; `get_statement` plays `then` and repeats the
    last. `cancelled` replaces both once the statement is cancelled."""

    def __init__(self, first: Any, *then: Any, cancelled: Any = None) -> None:
        self.first, self.then, self.cancelled = first, list(then), cancelled
        self.calls: list[str] = []
        self.chunks: dict[int, Any] = {}
        self.gate = threading.Event()
        self.gate.set()

    @staticmethod
    def _give(answer: Any) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    def execute_statement(self, **_: object) -> Any:
        self.calls.append("execute")
        self.gate.wait(5)
        return self._give(self.first)

    def get_statement(self, id: str) -> Any:
        assert id == "s-1"
        self.calls.append("get")
        return self._give(self.then.pop(0) if len(self.then) > 1 else self.then[0])

    def cancel_execution(self, id: str) -> None:
        assert id == "s-1"
        self.calls.append("cancel")
        if self.cancelled is not None:
            self.then = [self.cancelled]

    def get_statement_result_chunk_n(self, id: str, index: int) -> Any:
        assert id == "s-1"
        self.calls.append(f"chunk {index}")
        return self._give(self.chunks[index])


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_run, "FIRST_POLL", 0.001)
    monkeypatch.setattr(_run, "SLOWEST_POLL", 0.002)
    monkeypatch.setattr(_run, "AFTER_CANCEL", 0.02)


def run(api: Api, operation: Operation, seconds: float = 5.0) -> Any:
    sql = DatabricksSql(
        lambda _token: api, "wh", lambda n, v: (n, v), timeout_seconds=seconds
    )
    return sql.execute("tok", operation)


async def test_a_slow_statement_is_polled_until_it_ends() -> None:
    api = Api(reply("PENDING"), reply("RUNNING"), reply("SUCCEEDED", [["a"]]))
    assert (await run(api, READ)).rows == (("a",),)
    assert api.calls == ["execute", "get", "get"]
    api = Api(reply("PENDING"), reply("RUNNING"), reply("SUCCEEDED", [["3"]]))
    assert (await run(api, WRITE)).affected == 3


@pytest.mark.parametrize(
    ("operation", "cancelled", "code"),
    [
        (READ, reply("CANCELED"), "unavailable"),
        (WRITE, reply("CANCELED"), "uncertain"),
        (WRITE, reply("CLOSED"), "uncertain"),
        (WRITE, None, "uncertain"),  # the platform never says how it ended
        (WRITE, reply("FAILED", error_code="X", message="y"), "unavailable"),
    ],
)
async def test_a_statement_past_its_time_is_cancelled(
    operation: Operation, cancelled: Any, code: str
) -> None:
    api = Api(reply("RUNNING"), reply("RUNNING"), cancelled=cancelled)
    with pytest.raises(GovernedError) as refused:
        await run(api, operation, 0.02)
    assert refused.value.code == code
    assert api.calls.count("cancel") == 1


async def test_a_write_that_finished_before_the_cancel_is_a_success() -> None:
    done = reply("SUCCEEDED", [["1"]])
    api = Api(reply("RUNNING"), reply("RUNNING"), cancelled=done)
    assert (await run(api, WRITE, 0.02)).affected == 1


@pytest.mark.parametrize(
    ("error", "read", "write"),
    [
        (SdkError("PERMISSION_DENIED"), "permission_denied", "permission_denied"),
        (SdkError("INVALID_PARAMETER_VALUE"), "unavailable", "unavailable"),
        (SdkError("INTERNAL_ERROR"), "unavailable", "uncertain"),
        (TimeoutError(), "unavailable", "uncertain"),
    ],
)
async def test_a_submit_that_fails_says_whether_a_write_may_have_happened(
    error: Exception, read: str, write: str
) -> None:
    for operation, code in ((READ, read), (WRITE, write)):
        with pytest.raises(GovernedError) as refused:
            await run(Api(error), operation)
        assert refused.value.code == code


async def test_losing_sight_of_a_write_is_uncertain() -> None:
    gone = SdkError("INTERNAL_ERROR")
    api = Api(reply("RUNNING"), gone, gone, reply("SUCCEEDED", [["1"]]))
    assert (await run(api, WRITE)).affected == 1
    api = Api(reply("RUNNING"), gone)
    with pytest.raises(GovernedError, match="uncertain"):
        await run(api, WRITE)
    assert api.calls[-1] == "cancel"


async def test_a_write_that_succeeded_is_never_reported_as_failed() -> None:
    with pytest.raises(GovernedError, match="uncertain"):
        await run(Api(reply("SUCCEEDED", [["not a number"]])), WRITE)


async def test_a_caller_who_leaves_cancels_the_statement() -> None:
    api = Api(reply("RUNNING"), reply("RUNNING"))
    task = asyncio.create_task(run(api, WRITE))
    while "get" not in api.calls:
        await asyncio.sleep(0.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await _until(lambda: "cancel" in api.calls)


async def test_a_caller_who_leaves_during_the_submit_cancels_it_too() -> None:
    api = Api(reply("RUNNING"), reply("RUNNING"))
    api.gate.clear()
    task = asyncio.create_task(run(api, WRITE))
    await _until(lambda: api.calls == ["execute"])
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert api.calls == ["execute"]
    api.gate.set()
    await _until(lambda: "cancel" in api.calls)


async def _until(check: Any) -> None:
    async with asyncio.timeout(2):
        while not check():
            await asyncio.sleep(0.001)


def chunk(rows: list[list[str]], following: int | None = None) -> Any:
    return SimpleNamespace(data_array=rows, next_chunk_index=following)


async def test_every_chunk_is_read_up_to_the_limit() -> None:
    api = Api(reply("SUCCEEDED", [["a"], ["b"]], 1))
    api.chunks = {1: chunk([["c"]], 2), 2: chunk([["d"]])}
    assert [r[0] for r in (await run(api, READ)).rows] == ["a", "b", "c", "d"]
    api.calls.clear()
    few = NamedRead("SELECT id FROM {x}", (), {}, 3)
    assert len((await run(api, few)).rows) == 3
    assert api.calls == ["execute", "chunk 1"]


async def test_a_result_that_cannot_be_read_whole_is_not_returned() -> None:
    for broken in (chunk([["c"]], 1), SdkError("NOT_FOUND")):
        api = Api(reply("SUCCEEDED", [["a"]], 1))
        api.chunks = {1: broken}
        with pytest.raises(GovernedError, match="unavailable"):
            await run(api, READ)


def test_the_time_limit_must_be_a_time() -> None:
    for bad in (0, -1, float("inf"), float("nan")):
        with pytest.raises(GovernedError, match="invalid_request"):
            run(Api(None), READ, bad)
