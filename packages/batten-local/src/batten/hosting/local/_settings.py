"""The limits and the place of a local host."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class LocalSettings:
    data: Path
    port: int
    max_concurrency: int
    timeout_seconds: float
    max_body_bytes: int
    max_sessions: int
    session_ttl_seconds: float
    max_operation_seconds: float | None = None
    max_job_seconds: float | None = None

    def __post_init__(self) -> None:
        if any(
            type(value) is not int
            for value in (
                self.port,
                self.max_concurrency,
                self.max_body_bytes,
                self.max_sessions,
            )
        ):
            raise ValueError("integer local limits required")
        if any(
            type(value) not in (int, float) or not math.isfinite(value)
            for value in (self.timeout_seconds, self.session_ttl_seconds)
        ):
            raise ValueError("finite local deadlines required")
        if not self.data.is_absolute() or not 1024 <= self.port <= 65535:
            raise ValueError("absolute local data path and unprivileged port required")
        if (
            min(
                self.max_concurrency,
                self.timeout_seconds,
                self.max_body_bytes,
                self.max_sessions,
                self.session_ttl_seconds,
            )
            <= 0
        ):
            raise ValueError("explicit positive local limits required")
