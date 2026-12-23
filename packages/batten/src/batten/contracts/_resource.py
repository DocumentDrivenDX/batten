"""The resource an operation acts on, as its manifest entry declares it (CONTRACT-035)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

RESOURCE_SLOTS = ("resource_kind", "resource_action", "resource_id")


@dataclass(frozen=True)
class Resource:
    kind: str
    input: str
    action: str

    def __post_init__(self) -> None:
        if not all(
            isinstance(v, str) and v for v in (self.kind, self.input, self.action)
        ):
            raise ValueError("a resource names its kind, input and action")


def resource_id(resource: Resource, inputs: object) -> str | None:
    value = inputs.get(resource.input) if isinstance(inputs, Mapping) else None
    if isinstance(value, Mapping) and set(value) == {"string"}:
        value = value["string"]
    return value if isinstance(value, str) and value else None
