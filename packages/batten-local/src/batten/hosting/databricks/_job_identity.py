from __future__ import annotations

from typing import cast

from batten.contracts import Actor
from batten.hosting.local.artifacts import may_call

from ._deployment import Deployment
from ._invited import joined_operations
from ._jobs_plan import JobsPlan


class JobIdentity:
    def __init__(self, deployment: Deployment, plan: JobsPlan) -> None:
        self._entry = deployment.identities[plan.run_as]
        joined = joined_operations(deployment.invitations)
        self._subject, self._functions = plan.run_as, plan.functions | joined
        roles = cast(list[str], self._entry["roles"])
        self._granted = frozenset(
            f for f in self._functions if may_call(deployment.grants, f, roles)
        )
        if not joined <= self._granted:
            raise ValueError("the jobs service principal may not call `joined`")

    def actor(self) -> Actor:
        return Actor(self._subject, session=self._entry["id"], kind="batch")

    async def check(self, actor: Actor, operation: str) -> bool:
        return (
            actor == self.actor()
            and operation in self._functions
            and operation in self._granted
        )


__all__ = ["JobIdentity"]
