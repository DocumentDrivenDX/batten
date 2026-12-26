"""Names, constants and small workspace lookups for the host probes (`workspace_host.py`)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from workspace_stores import PREFIX, databricks, user_name

SCOPE_KEYS = ("ledger-hmac", "probe-value")

SUFFIXES = ("a", "b", "c")

SCHEMA = "batten_host"

COMPONENTS = ["permissions", "realtime", "notify"]


@dataclass(frozen=True)
class HostNames:
    token: str

    @property
    def project(self) -> str:
        return f"{PREFIX}host-{self.token}"

    @property
    def scope(self) -> str:
        return f"{PREFIX}host-{self.token}"

    @property
    def apps(self) -> tuple[str, ...]:
        return tuple(f"{PREFIX}host-{self.token}-{s}" for s in SUFFIXES)

    @property
    def branch(self) -> str:
        return f"projects/{self.project}/branches/production"

    @property
    def endpoint(self) -> str:
        return f"{self.branch}/endpoints/primary"

    @property
    def job_prefix(self) -> str:
        return f"{PREFIX}host-{self.token}-job"

    @property
    def job_names(self) -> tuple[str, str]:
        return (f"{self.job_prefix}.job.stamp", f"{self.job_prefix}.schedule.tick")

    @property
    def folder(self) -> str:
        return f"{PREFIX}host-{self.token}"


def plan(names: HostNames) -> list[str]:
    return [
        f"Lakebase project  {names.project} (PostgreSQL 18, 300 s suspend)",
        f"secret scope      {names.scope} with fabricated ledger-hmac and probe-value",
        *(f"app               {app}" for app in names.apps),
        f"workspace folder  /Workspace/Users/<you>/{names.folder} (source of the Apps)",
    ]


def workspace(profile: str) -> tuple[str, str, str]:
    """The operator's email and SCIM id, and the workspace id (the proxy forwards
    `id@workspace`)."""
    me = json.loads(databricks(profile, "current-user", "me"))
    env = json.loads(databricks(profile, "auth", "env"))["env"]
    found = re.search(r"adb-(\d+)", env["DATABRICKS_HOST"])
    assert found is not None
    return str(me["userName"]).lower(), str(me["id"]), found.group(1)


def app_info(profile: str, app: str) -> dict[str, str]:
    info = json.loads(databricks(profile, "apps", "get", app))
    return {"url": info["url"], "client_id": info["service_principal_client_id"]}


def remote(profile: str, names: HostNames) -> str:
    return f"/Workspace/Users/{user_name(profile)}/{names.folder}"


def named(names: HostNames, letter: str) -> str:
    return f"{names.folder}-{letter}"
