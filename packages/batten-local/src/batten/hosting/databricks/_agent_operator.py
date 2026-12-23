from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from batten.tether import AgentBindingConfig, Attributes, Authorize, Fact


@dataclass(frozen=True)
class AgentOperator:
    binding: AgentBindingConfig
    facts: Mapping[str, Fact] = field(default_factory=dict)
    authorize: Authorize | None = None
    attributes: Attributes | None = None


__all__ = ["AgentOperator"]
