"""How long one call may take: the host's default, or an operation's own capped limit."""

from __future__ import annotations

import math

from batten.contracts import HostConfig, Operation


def _positive(value: float) -> bool:
    return type(value) in {int, float} and math.isfinite(value) and value > 0


def check_limits(config: HostConfig) -> None:
    ceiling = config.max_operation_seconds
    declared = [op.timeout_seconds for op in config.operations]
    if (
        type(config.max_concurrency) is not int
        or config.max_concurrency < 1
        or not _positive(config.timeout_seconds)
        or not all(_positive(n) for n in declared if n is not None)
        or (ceiling is not None and not _positive(ceiling))
        or (ceiling is not None and ceiling < config.timeout_seconds)
    ):
        raise ValueError("positive host limits required")


def call_limit(config: HostConfig, operation: Operation | None) -> float:
    """What the operation declares, up to the operator's ceiling; else the default."""
    if operation is None or operation.timeout_seconds is None:
        return config.timeout_seconds
    ceiling = config.max_operation_seconds or config.timeout_seconds
    return min(operation.timeout_seconds, ceiling)
