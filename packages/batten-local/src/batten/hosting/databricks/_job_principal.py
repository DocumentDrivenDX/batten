from __future__ import annotations

import asyncio
from collections.abc import Callable

from batten.lakebase import workspace_client

from ._deployment import JobsPlan
from ._documents import SERVICE

SignedIn = Callable[[], str]
SECONDS = 30.0


class SdkMissing(ValueError):
    pass


def workspace_user() -> str:
    try:
        client = workspace_client()
    except ImportError:
        raise SdkMissing(
            "databricks-sdk is needed to check who the job runs as;"
            " install novirhyza-batten-local[lakebase]"
        ) from None
    return str(client.current_user.me().user_name or "")


def application_id(plan: JobsPlan) -> str:
    found = SERVICE.fullmatch(plan.run_as)
    if found is None:
        raise ValueError("jobs run as a service principal only")
    return found.group(1)


async def check_principal(plan: JobsPlan, signed_in: SignedIn) -> None:
    try:
        async with asyncio.timeout(SECONDS):
            found = await asyncio.to_thread(signed_in)
    except SdkMissing:
        raise
    except Exception:
        raise ValueError("the workspace did not say who this job runs as") from None
    if found.casefold() != application_id(plan).casefold():
        raise ValueError(
            "this process does not run as the bound service principal;"
            " a job never runs as a person"
        )
