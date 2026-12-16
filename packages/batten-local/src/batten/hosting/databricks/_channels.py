"""Admission of the channels a `umf.app.local-postgres/2` worker may emit to."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from batten.messaging import parse_requirements as parse_messaging
from batten.umf_postgres.local.prepared import PreparedCommand

from ._stores_binding import StoresPlan

PROFILE = "umf.app.hosted-postgres/1"
PROFILE_2 = "umf.app.hosted-postgres/2"
LOCAL_2 = "umf.app.local-postgres/2"


def profile_of(command: PreparedCommand) -> str:
    """The hosted profile whose digest pins the worker: /2 when the command is a /2 command."""
    return PROFILE_2 if command.value["format"] == LOCAL_2 else PROFILE


def declared_settings(
    extras: Mapping[str, dict[str, Any]],
    command: PreparedCommand | None,
    stores: StoresPlan | None,
) -> dict[str, object]:
    """The declared capability settings, after checking the worker's channels against them."""
    settings = {name: entry["settings"][name] for name, entry in extras.items()}
    if command is not None:
        _check_channels(command.value.get("channels") or {}, settings, stores)
    return settings


def _check_channels(
    channels: Mapping[str, Mapping[str, Any]],
    settings: Mapping[str, object],
    stores: StoresPlan | None,
) -> None:
    """Every channel the worker may emit to must be a declared messaging requirement that the
    stores schema holds, so staging and consumers share one outbox. Nothing falls back to
    publishing after commit."""
    if not channels:
        return
    if stores is None or "messaging" not in stores.components:
        raise ValueError("emitted channels need the stores binding to list messaging")
    declared = {r.resource: r for r in parse_messaging(settings.get("messaging", []))}
    for name, channel in channels.items():
        requirement = declared.get(channel["resource"])
        if (
            requirement is None
            or requirement.mode != channel["mode"]
            or set(requirement.subscriptions) != set(channel["subscriptions"])
            or channel["profile"] not in requirement.profiles
            or not {"publish", "stage"} <= set(requirement.operations)
        ):
            raise ValueError(
                f"emitted channel {name} differs from the declared messaging"
            )
