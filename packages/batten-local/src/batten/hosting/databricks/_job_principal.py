"""Who a Databricks job process really runs as (ADR-018).

A run is recorded as the service principal that the host binding names. Databricks decides who
the process signs in as: the job's `run_as`, or whoever runs the command by hand. The two must be
the same, or the audit record would name an identity that did not act."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from ._deployment import JobsPlan
from ._documents import SERVICE

SignedIn = Callable[[], str]
SECONDS = 30.0


class SdkMissing(ValueError):
    """The one failure to ask that says what is wrong: Batten wrote its text."""


def workspace_user() -> str:
    """The workspace's own answer for this process's credentials: a person's email, or a
    service principal's application id."""
    try:
        from databricks.sdk import WorkspaceClient
    except ImportError:
        raise SdkMissing(
            "databricks-sdk is needed to check who the job runs as;"
            " install novirhyza-batten-local[lakebase]"
        ) from None
    return str(WorkspaceClient().current_user.me().user_name or "")


def application_id(plan: JobsPlan) -> str:
    found = SERVICE.fullmatch(plan.run_as)
    if found is None:
        raise ValueError("jobs run as a service principal only")
    return found.group(1)


async def check_principal(plan: JobsPlan, signed_in: SignedIn) -> None:
    """Refuse a process that is not the bound service principal. It says neither who it is
    nor why the workspace did not answer: both can hold a name or a host."""
    try:
        async with asyncio.timeout(SECONDS):
            found = await asyncio.to_thread(signed_in)
    except SdkMissing:
        raise
    except Exception:  # the SDK's own ValueError names the host and how it signs in
        raise ValueError("the workspace did not say who this job runs as") from None
    if found.casefold() != application_id(plan).casefold():
        raise ValueError(
            "this process does not run as the bound service principal;"
            " a job never runs as a person"
        )
