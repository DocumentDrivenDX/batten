"""What a prepared release declares about its resources (CONTRACT-035), read the same way by
every host that serves one."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, cast

from batten.contracts import Actor, Operation, Resource
from batten.entitlements import EntitlementSettings, parse_entitlements


@dataclass(frozen=True)
class ReleaseEntitlements:
    """`capabilities.json` `entitlements` (the settings) and `resources` (for each action, the
    resource it acts on)."""

    settings: EntitlementSettings | None = None
    resources: Mapping[str, Resource] = field(default_factory=dict)

    @classmethod
    def take(cls, declared: dict[str, object]) -> ReleaseEntitlements:
        """Remove both members from `declared` and parse them."""
        settings = declared.pop("entitlements", None)
        resources = declared.pop("resources", {})
        if not isinstance(resources, dict) or (resources and settings is None):
            raise ValueError("capabilities.json declares invalid resources")
        return cls(
            None if settings is None else parse_entitlements(settings),
            {
                name: parse_resource(value)
                for name, value in cast(dict[str, object], resources).items()
            },
        )

    def apply(self, operations: tuple[Operation, ...]) -> tuple[Operation, ...]:
        """The operations with their resources; those a kind's `resolve` names are reads."""
        reads = frozenset[str]() if self.settings is None else self.settings.resolves
        missing = sorted(set(self.resources) - {o.id for o in operations})
        if missing:
            raise ValueError(
                f"resources name actions the release does not declare: {', '.join(missing)}"
            )
        return tuple(
            replace(
                o,
                mutation=o.mutation and o.id not in reads,
                resource=self.resources.get(o.id),
            )
            for o in operations
        )


def parse_resource(value: object) -> Resource:
    if not isinstance(value, dict) or set(value) != {"kind", "input", "action"}:
        raise ValueError("the release declares invalid resources")
    return Resource(**cast(dict[str, str], value))


def fixture_groups(actors: Mapping[str, Mapping[str, Any]], actor: Actor) -> list[str]:
    """The groups a local fixture actor is declared with, none when it names none."""
    return list(actors[actor.subject].get("groups", ()))
