"""Resource entitlements, `batten.entitlements/1` (CONTRACT-035): which person or group may
perform an action on which resource. Deny by default; a deny row overrides every allow.

The host enforces them for each operation that declares a `resource`. Code that must ask the
same question elsewhere uses `host.entitlements.decide`."""

from ._decide import Entitlements
from ._values import (
    PERSON_ID,
    Decision,
    EntitlementRow,
    EntitlementRows,
    EntitlementSettings,
    EntitlementSource,
    Kind,
    check_operations,
    parse_entitlements,
)

__all__ = [
    "PERSON_ID",
    "Decision",
    "EntitlementRow",
    "EntitlementRows",
    "EntitlementSettings",
    "EntitlementSource",
    "Entitlements",
    "Kind",
    "check_operations",
    "parse_entitlements",
]
