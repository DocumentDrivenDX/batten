"""What an operator supplies for a release that declares agents."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from batten.tether import AgentBindingConfig, Attributes, Authorize, Fact


@dataclass(frozen=True)
class AgentOperator:
    """Bound as `DatabricksBindings.agents`.

    `binding` holds Tether's limits and the models' context sizes; leave its `storage` None,
    because the host uses the agent schema of the stores binding. `facts` are the application's
    state facts and `authorize` its resource rules (CONTRACT-033 Policy composition). `attributes`
    says what each of an agent's audit frames and its model calls' spans carry, such as the
    workflow a session belongs to."""

    binding: AgentBindingConfig
    facts: Mapping[str, Fact] = field(default_factory=dict)
    authorize: Authorize | None = None
    attributes: Attributes | None = None


__all__ = ["AgentOperator"]
