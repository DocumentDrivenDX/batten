"""The operations of a prepared release, as every host that serves one declares them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from batten.contracts import Operation, attribute_slots

from ._grants import _roles

Slots = Mapping[str, tuple[tuple[str, str], ...]]
# A read a hook answers, by operation id: the roles that may call it.
Reads = Mapping[str, frozenset[str]]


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


def parse_reads(declared: object) -> dict[str, frozenset[str]]:
    """`capabilities.json` `reads`: each read a hook answers, and the roles that may call it.

    A read has no worker action, so nothing but the host can decide who may call it: it
    must name `roles`. A `policy` needs the worker and is refused, and so is a read that
    declares no `authorization` (CONTRACT-035 rule 7)."""
    if not isinstance(declared, dict):
        raise ValueError("capabilities.json declares invalid reads")
    reads: dict[str, frozenset[str]] = {}
    for name, value in declared.items():
        if not isinstance(value, dict) or "authorization" not in value:
            raise ValueError(f"read {name} declares no authorization")
        if set(value) != {"authorization"}:
            raise ValueError(f"read {name} declares more than its authorization")
        try:
            roles = _roles(value["authorization"])
        except ValueError:
            roles = None
        if not roles:
            raise ValueError(f"read {name} must name the roles that may call it")
        reads[name] = roles
    return reads


def release_operations(
    names: Sequence[str], slots: Slots, reads: Sequence[str] = ()
) -> tuple[Operation, ...]:
    """The snapshot, every declared action and every read a hook answers, each with its
    audit attributes. A read is not a mutation: no key, and a deadline is `unavailable`."""
    unknown = sorted(set(slots) - set(names) - set(reads))
    if unknown:
        raise ValueError(
            f"audit attributes name actions the release does not declare: {', '.join(unknown)}"
        )
    return (
        Operation("snapshot", False),
        *(Operation(name, True, attributes=slots.get(name, ())) for name in names),
        *(Operation(name, False, attributes=slots.get(name, ())) for name in reads),
    )
