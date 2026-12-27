from __future__ import annotations

from . import _lock
from ._documents import pin

LOCK = "databricks-apps"
MCP_LOCK = "databricks-apps-mcp"
APPS = (LOCK, MCP_LOCK)


def installed_cohort(profile: str = LOCK) -> dict[str, str]:
    return pin(f"batten.lock/{profile}", _lock.read(profile))


def cohort_profile(cohort: object) -> str | None:
    return next((name for name in APPS if cohort == installed_cohort(name)), None)
