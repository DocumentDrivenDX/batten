"""Who may receive an application channel: the operator's audience list (CONTRACT-023)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Literal

from ._values import ChannelSpec, RealtimeError

Audience = frozenset[str] | Literal["everyone"]


class AudienceAccess:
    """`Access` from audiences keyed by channel id.

    `"everyone"` means every identity the host admits (`is_person`), a frozenset names
    subjects. A `user` channel needs no entry: the broker delivers it only to the identity
    it was sent to. An `application` channel with no entry is refused, and `admit` refuses
    a host whose declared channels and audiences disagree."""

    def __init__(
        self, audiences: Mapping[str, Audience], is_person: Callable[[str], bool]
    ) -> None:
        self._audiences, self._is_person = dict(audiences), is_person
        self._scopes: dict[str, str] = {}

    def admit(self, specs: Sequence[ChannelSpec]) -> None:
        self._scopes = {spec.id: spec.scope for spec in specs}
        stray = sorted(self._audiences.keys() - self._scopes.keys())
        if stray:
            raise RealtimeError("capability_unavailable", f"undeclared: {stray[0]}")
        for spec in specs:
            if spec.scope == "application" and spec.id not in self._audiences:
                raise RealtimeError("capability_unavailable", f"no audience: {spec.id}")

    async def allowed(self, subject: str, channel: str) -> bool:
        scope = self._scopes.get(channel)
        if scope is None or not self._is_person(subject):
            return False
        audience = self._audiences.get(channel)
        if audience is None:
            return scope == "user"
        return audience == "everyone" or subject in audience
