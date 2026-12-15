"""The operations of a prepared release, as every host that serves one declares them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from batten.contracts import Operation, attribute_slots

Slots = Mapping[str, tuple[tuple[str, str], ...]]


def parse_slots(declared: object) -> Slots:
    """`capabilities.json` `audit`: for each action, its attribute slots and the input field
    each one copies (CONTRACT-001)."""
    if not isinstance(declared, dict):
        raise ValueError("capabilities.json declares invalid audit attributes")
    try:
        return {str(name): attribute_slots(slots) for name, slots in declared.items()}
    except ValueError:
        raise ValueError(
            "capabilities.json declares invalid audit attributes"
        ) from None


def release_operations(names: Sequence[str], slots: Slots) -> tuple[Operation, ...]:
    """The snapshot and every declared action, each with its audit attributes."""
    unknown = sorted(set(slots) - set(names))
    if unknown:
        raise ValueError(
            f"audit attributes name actions the release does not declare: {', '.join(unknown)}"
        )
    return (
        Operation("snapshot", False),
        *(Operation(name, True, attributes=slots.get(name, ())) for name in names),
    )
