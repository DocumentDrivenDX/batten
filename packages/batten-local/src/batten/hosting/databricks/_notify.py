from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from batten.capabilities import NotifyBindingConfig
from batten.hosting.local import build_notify
from batten.network.egress import Transport
from batten.notify import Limits, SendLedger
from batten.notify import valid_address as valid_address
from batten.secrets import SecretsError, SecretSource

SETTINGS = {"channels", "chat_ids"}
DATABRICKS_LIMITS = Limits(sends=60, window_seconds=60, per_recipient=5, daily=2000)


@dataclass(frozen=True)
class RosterDirectory:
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
    for name, read in built.secrets:
        try:
            await read()
        except SecretsError:
            raise ValueError(
                f"notify setting {name} names a secret that cannot be read"
            ) from None
    return built.binding
