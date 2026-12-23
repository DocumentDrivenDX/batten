"""A hosted job run carries its start as the `issued_at` a `/2` write requires."""

from __future__ import annotations

from typing import Any

import pytest
from batten.hosting.databricks._job import request_from, utc_instant, wheel_task


def test_a_run_start_becomes_a_utc_instant_with_a_z() -> None:
    assert utc_instant("2026-12-09T03:00:00.123+00:00") == "2026-12-09T03:00:00.123Z"
    assert utc_instant("2026-12-09T05:00:00+02:00") == "2026-12-09T03:00:00.000Z"
    assert utc_instant("") is None


def test_the_printed_jobs_pass_milliseconds() -> None:
    """`job.start_time.iso_datetime` has no offset on a workspace, so the jobs do not use it."""
    task: Any = wheel_task({}, "a", "b")("job", "f")
    parameters = task["python_wheel_task"]["parameters"]
    given = parameters[parameters.index("--issued-at") + 1]
    assert given == "{{job.start_time.timestamp_ms}}"
    assert utc_instant("1797346211172") == "2026-12-15T14:50:11.172Z"


@pytest.mark.parametrize("text", ["yesterday", "2026-12-09T03:00:00", "20261209"])
def test_a_value_that_is_not_an_instant_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        utc_instant(text)


def test_the_request_keeps_the_start_so_a_retry_resends_it_unchanged() -> None:
    request = request_from("approve", "{}", "k", "1", "ana", "2026-12-09T03:00:00Z")
    assert request.issued_at == "2026-12-09T03:00:00.000Z"
    assert request_from("approve", "{}", "k", "1", "ana").issued_at is None
