"""Declarations and values for `batten.ontology/1` (CONTRACT-019)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

SLUG = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
CONSISTENCY = ("latest", "bulk")


class OntologyError(Exception):
    """A refusal with a code; never a statement, row or token."""

    def __init__(self, code: str, item: str | None = None) -> None:
        super().__init__(code if item is None else f"{code}: {item}")
        self.code = code
        self.item = item


@dataclass(frozen=True)
class OntologySpec:
    modules: frozenset[str]
    actions: frozenset[str] = frozenset()
    consistency: str = "latest"


@dataclass(frozen=True)
class Rows:
    columns: tuple[str, ...]
    rows: tuple[Mapping[str, object], ...]
    truncated: bool
    served_by: str
    position: str
    consistency: str


@dataclass(frozen=True)
class Receipt:
    action: str
    created: int = 0
    updated: int = 0
    deleted: int = 0
    linked: int = 0
    unlinked: int = 0
    token: str = ""
    replayed: bool = False
    extra: Mapping[str, object] = field(default_factory=dict)


def _names(value: object, required: bool) -> frozenset[str]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or (required and not value)
        or not all(isinstance(item, str) and SLUG.fullmatch(item) for item in value)
    ):
        raise OntologyError("invalid_requirement")
    return frozenset(str(item) for item in value)


def parse_ontology(settings: object) -> OntologySpec:
    """Validate `settings.ontology` against the schema in CONTRACT-019."""
    if not isinstance(settings, Mapping) or "modules" not in settings:
        raise OntologyError("invalid_requirement")
    if not set(settings) <= {"modules", "actions", "consistency"}:
        raise OntologyError("invalid_requirement")
    consistency = settings.get("consistency", "latest")
    if consistency not in CONSISTENCY:
        raise OntologyError("invalid_requirement")
    return OntologySpec(
        _names(settings["modules"], True),
        _names(settings.get("actions", []), False),
        str(consistency),
    )
