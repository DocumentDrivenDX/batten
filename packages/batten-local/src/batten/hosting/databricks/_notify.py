"""Notification binding for the Databricks host (internal; the host construction calls it).

A deployed host needs a ledger that survives restarts and is shared by every instance, so a
binding is refused unless the ledger says `durable = True`. The PostgreSQL send ledger is not
built yet (wave B of the notifications design), so no ledger in this repository qualifies and
the host refuses a release that declares notification channels (`_deployment.py`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from batten.capabilities import NotifyBindingConfig
from batten.hosting.local import build_notify
from batten.network.egress import Transport
from batten.notify import Limits, SendLedger
from batten.notify import valid_address as valid_address
from batten.secrets import SecretSource

SETTINGS = {"channels", "chat_ids"}
# A deployed host starts tighter than the local one; every number is an operator setting.
DATABRICKS_LIMITS = Limits(sends=60, window_seconds=60, per_recipient=5, daily=2000)


@dataclass(frozen=True)
class RosterDirectory:
    """Addresses from the deployment's identity roster (`Deployment.identities`), keyed by
    the person's subject. A service principal has no email, so it is never addressed.
    `chat_ids` maps an identity to its id on the chat service. Operator-curated data only:
    no workspace directory lookup."""

    roster: Mapping[str, Mapping[str, object]]
    chat_ids: Mapping[str, str] = field(default_factory=dict)

    async def address(self, recipient: str, kind: str) -> str | None:
        if kind == "chat":
            return self.chat_ids.get(recipient) or None
        entry = self.roster.get(recipient)
        email = entry.get("email") if entry is not None else None
        return email if isinstance(email, str) and valid_address(email) else None


def _chat_ids(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ValueError("notify setting chat_ids must be an object")
    found = cast("Mapping[object, object]", value)
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in found.items()):
        raise ValueError("notify setting chat_ids must map identities to ids")
    return cast("dict[str, str]", dict(found))


async def notify_binding(
    settings: Mapping[str, object],
    *,
    ledger: SendLedger,
    secrets: SecretSource,
    transport: Transport,
    roster: Mapping[str, Mapping[str, object]],
) -> NotifyBindingConfig:
    """Build the binding, or raise `ValueError` naming the setting (never a value).

    Refuses a ledger that is not durable, a lease that does not exceed the backend's worst
    case, a limit out of range, and a credential secret that cannot be read now."""
    if getattr(ledger, "durable", False) is not True:
        raise ValueError("a durable notification send ledger is required")
    extra = sorted(set(settings) - SETTINGS)
    if extra:
        raise ValueError(f"unknown notify setting {extra[0]}")
    built = build_notify(
        settings,
        ledger=ledger,
        directory=RosterDirectory(roster, _chat_ids(settings.get("chat_ids", {}))),
        secrets=secrets,
        transport=transport,
        defaults=DATABRICKS_LIMITS,
    )
    for name, key in built.secrets:
        if await secrets.read(key) is None:
            raise ValueError(
                f"notify setting {name} names a secret that cannot be read"
            )
    return built.binding
