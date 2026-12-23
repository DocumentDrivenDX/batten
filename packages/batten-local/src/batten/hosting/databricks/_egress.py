"""The network-egress binding a deployed Databricks host passes to `HostCapabilities`.

It is the same transport as the local host, with the address policy always on: there is no
setting to allow private addresses on a deployed app. Approved hosts and secret pairing are
left empty on purpose. The permission ledger the host always binds replaces both from
approved grants (`egress/host/<host>`, `secrets/send/<purpose>@<host>`,
`egress/person/<audience>@<host>`, `egress/public/<connection>`), so there is no second, operator-supplied approval path.
Without a ledger nothing is reachable.

A connection that asks for the signed-in person's token gets it from `PersonExchange`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import cast

from batten.capabilities import EgressBinding
from batten.contracts import Actor
from batten.governed import Credentials
from batten.network.egress import Caps
from batten.network.egress.https import HttpsTransport

SETTINGS = {"timeout_ms", "response_bytes"}


def egress_binding(settings: Mapping[str, object] | None = None) -> EgressBinding:
    """Build the binding from the two host ceilings; unknown fields are refused by name."""
    section = settings or {}
    for key in section:
        if key not in SETTINGS:
            raise ValueError(f"egress setting {key} is not supported on this host")
    defaults = Caps()
    timeout = section.get("timeout_ms", defaults.timeout_ms)
    size = section.get("response_bytes", defaults.response_bytes)
    if not all(type(n) is int and n > 0 for n in (timeout, size)):
        raise ValueError("egress limits must be positive integers")
    return EgressBinding(
        HttpsTransport(), Caps(cast("int", timeout), cast("int", size))
    )


WORKSPACE = "databricks-workspace"
"""The audience that is the App's own workspace."""

Exchange = Callable[[str], Awaitable[str | None]]
"""Trades the person's forwarded token for one another service accepts; None when that service
has none for them. It must not keep, log or print either token."""


@dataclass(frozen=True)
class PersonExchange:
    """How the operator lets a connection act as the signed-in person.

    `audiences` gives an exchange for each audience a release may name. `workspace` is the
    workspace's own host name: the audience `databricks-workspace` needs no exchange, and sends
    the forwarded token itself, to that host only. The ledger approves every pair of audience
    and host as well."""

    audiences: Mapping[str, Exchange] = field(default_factory=dict)
    workspace: str | None = None

    def __post_init__(self) -> None:
        if WORKSPACE in self.audiences:
            raise ValueError(f"{WORKSPACE} is the workspace itself and has no exchange")
        if self.workspace is not None and (
            "/" in self.workspace or self.workspace != self.workspace.lower()
        ):
            raise ValueError("expected the workspace's bare host name")


class ForwardedPersonTokens:
    """`batten.capabilities.PersonTokens` from the token the gate holds."""

    def __init__(self, exchange: PersonExchange, credentials: Credentials) -> None:
        self._exchange, self._credentials = exchange, credentials

    async def token(self, actor: Actor, audience: str, host: str) -> str | None:
        held = await self._credentials.credential(actor)
        if held is None:
            return None
        if audience == WORKSPACE:
            return held if host == self._exchange.workspace else None
        exchange = self._exchange.audiences.get(audience)
        if exchange is None:
            return None
        token = await exchange(held)
        # The new token is for this request only: not once the request has ended.
        live = await self._credentials.credential(actor)
        return token if live is not None else None

    def __repr__(self) -> str:
        return "ForwardedPersonTokens()"


def with_person(
    binding: EgressBinding | None,
    exchange: PersonExchange | None,
    credentials: Credentials,
) -> EgressBinding | None:
    """The egress binding with the host's own source of the person's token."""
    if binding is None or exchange is None:
        return binding
    return replace(binding, person=ForwardedPersonTokens(exchange, credentials))
