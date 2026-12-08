"""One set of `TablePort` cases over the approval-desk model, run on both backends."""

from __future__ import annotations

from typing import cast

import pytest
from batten.contracts import OperationCall, OperationOutcome
from relational_backends import Backend
from relational_fixtures import backend, lakebase_fake

pytestmark = pytest.mark.integration


def call(
    backend: Backend,
    person: str,
    operation: str,
    inputs: dict[str, object],
    key: str | None = None,
    phase: str = "invoke",
) -> OperationCall:
    return OperationCall(operation, inputs, backend.actor(person), key, phase)


async def submit(
    backend: Backend, person: str, title: str, key: str
) -> OperationOutcome:
    return await backend.operations.invoke(
        call(backend, person, "submit", {"title": title}, key)
    )


async def titles(backend: Backend, person: str) -> list[str]:
    outcome = await backend.operations.invoke(call(backend, person, "list", {}))
    assert outcome.status == "succeeded"
    rows = cast(list[dict[str, str]], outcome.result["rows"])
    return sorted(row["title"] for row in rows)


async def test_a_write_is_read_back(backend: Backend) -> None:
    written = await submit(backend, "alex", "Laptop", "k-1")
    assert written.status == "succeeded"
    assert await titles(backend, "alex") == ["Laptop"]


async def test_the_same_key_replays_the_first_result(backend: Backend) -> None:
    first = await submit(backend, "alex", "Laptop", "k-2")
    again = await submit(backend, "alex", "Laptop", "k-2")
    assert first.result["recovered"] is False
    assert again.result["recovered"] is True
    assert await titles(backend, "alex") == ["Laptop"]


async def test_the_same_key_with_another_body_is_refused(backend: Backend) -> None:
    await submit(backend, "alex", "Laptop", "k-3")
    other = await submit(backend, "alex", "Monitor", "k-3")
    assert other.status != "succeeded"
    assert await titles(backend, "alex") == ["Laptop"]


async def test_a_person_without_the_operation_never_reaches_the_database(
    backend: Backend,
) -> None:
    await submit(backend, "alex", "Laptop", "k-4")
    listed = await backend.operations.invoke(call(backend, "alex", "list", {}))
    request_id = cast(list[dict[str, str]], listed.result["rows"])[0]["id"]
    denied = await backend.operations.invoke(
        call(
            backend,
            "alex",
            "decide",
            {"id": request_id, "revision": "r", "decision": "approved"},
            "k-5",
        )
    )
    assert denied.status == "denied"


async def test_invalid_input_is_refused_before_any_statement(backend: Backend) -> None:
    refused = await backend.operations.invoke(
        call(backend, "alex", "submit", {"title": ""}, "k-6")
    )
    assert refused.status == "invalid"


async def test_a_second_provider_on_the_same_database_sees_the_rows(
    backend: Backend,
) -> None:
    await submit(backend, "alex", "Laptop", "k-7")
    second = await backend.reopen()
    try:
        assert await titles(second, "alex") == ["Laptop"]
    finally:
        await second.close()


async def test_two_providers_interleave_writes_without_losing_any(
    backend: Backend,
) -> None:
    second = await backend.reopen()
    try:
        for index in range(3):
            first = await submit(backend, "alex", f"a{index}", f"ka{index}")
            other = await submit(second, "alex", f"b{index}", f"kb{index}")
            assert (first.status, other.status) == ("succeeded", "succeeded")
        assert len(await titles(backend, "alex")) == 6
    finally:
        await second.close()


async def test_a_stopped_database_is_unavailable_with_no_native_text(
    backend: Backend,
) -> None:
    await submit(backend, "alex", "Laptop", "k-8")
    backend.stop()
    read = await backend.operations.invoke(call(backend, "alex", "list", {}))
    write = await submit(backend, "alex", "Monitor", "k-9")
    assert read.status == "unavailable"
    assert write.status in {"unavailable", "uncertain"}
    for outcome in (read, write):
        assert "postgres" not in str(outcome).lower() and "psycopg" not in str(outcome)


__all__ = ["backend", "lakebase_fake"]  # fixtures, imported from relational_fixtures
