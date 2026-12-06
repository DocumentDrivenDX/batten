"""The network-egress binding a deployed Databricks host passes to `HostCapabilities`.

It is the same transport as the local host, with the address policy always on: there is no
setting to allow private addresses on a deployed app. Approved hosts and secret pairing are
left empty on purpose. The permission ledger the host always binds replaces both from
approved grants (`egress/host/<host>`, `secrets/send/<purpose>@<host>`), so there is no
second, operator-supplied approval path. Without a ledger nothing is reachable."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from batten.capabilities import EgressBinding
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
