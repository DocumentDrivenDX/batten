"""The `app-data` binding of a deployed host: which provider serves it and how it connects.

The pinned host document names the provider. For Lakebase it also names the endpoint, host
and database the app's service principal may mint credentials for, so an environment edit
cannot redirect the app."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from batten.lakebase import LakebaseCredentials, LakebaseEndpoint, LakebasePin
from batten.umf_postgres.hosted import (
    HostedConnection,
    dsn_connection,
    lakebase_connection,
    require_tls_dsn,
)

PREPARED = "batten.postgres.prepared-worker"
PREPARED_LAKEBASE = "batten.lakebase.prepared-worker"
HOSTED = "batten.umf_postgres.hosted"
SHARED = "shared"
PROVIDERS = (PREPARED, PREPARED_LAKEBASE, HOSTED)
PIN_FIELDS = {"endpoint", "host", "database"}
CONNECTIONS = 16  # per process, unless BATTEN_DATABASE_CONNECTIONS says otherwise


@dataclass(frozen=True)
class ConnectionBudget:
    """How many database connections one host process may hold. `calls` is for the
    application's own data, opened per call; `stores` is the pool of every capability
    store; `agents` is the pool of the agent session store, when there is one. A host with several instances multiplies the total by their number."""

    calls: int = CONNECTIONS // 2
    stores: int = CONNECTIONS // 2
    agents: int = 0

    @classmethod
    def of(cls, total: int, *, agents: bool = False) -> ConnectionBudget:
        """Equal shares; what does not divide goes to `calls`."""
        shares = 3 if agents else 2
        if total < shares:
            raise ValueError("BATTEN_DATABASE_CONNECTIONS is too small")
        share = total // shares
        return cls(total - share * (shares - 1), share, share if agents else 0)

    @classmethod
    def from_environment(
        cls, env: Mapping[str, str] | None = None, *, agents: bool = False
    ) -> ConnectionBudget:
        env = environment() if env is None else env
        raw = env.get("BATTEN_DATABASE_CONNECTIONS", str(CONNECTIONS))
        if not raw.isascii() or not raw.isdecimal():
            raise ValueError("BATTEN_DATABASE_CONNECTIONS must be a whole number")
        return cls.of(int(raw), agents=agents)


@dataclass(frozen=True)
class DataBinding:
    """`pin` is set when the connection is Lakebase. `shared` when the UMF tables are installed
    on the shared person role and the host signs each call (SD-035)."""

    provider: str = PREPARED
    pin: LakebasePin | None = None
    shared: bool = False

    @property
    def tables(self) -> bool:
        """Whether this binding is the `TablePort` provider (`HostedTables`)."""
        return self.provider == HOSTED

    @property
    def per_person(self) -> bool:
        """UMF tables with a database role for each person."""
        return self.tables and not self.shared

    @property
    def placement(self) -> str:
        return "in-process" if self.tables else "child-process"


def data_binding(provider: object, settings: object) -> DataBinding:
    """The binding's provider and settings, or a refusal. Exact fields only."""
    if provider == HOSTED and isinstance(settings, dict) and "identity" in settings:
        if settings["identity"] != SHARED:
            raise ValueError("unsupported PostgreSQL binding or environment policy")
        rest = {k: v for k, v in settings.items() if k != "identity"}
        return replace(data_binding(provider, rest), shared=True)
    if provider == PREPARED and settings == {}:
        return DataBinding()
    if provider == PREPARED_LAKEBASE:
        return DataBinding(PREPARED_LAKEBASE, lakebase_pin(settings))
    if provider == HOSTED and settings == {"connection": "dsn"}:
        return DataBinding(HOSTED)
    if (
        provider == HOSTED
        and isinstance(settings, dict)
        and settings.get("connection") == "lakebase"
    ):
        rest = {k: v for k, v in settings.items() if k != "connection"}
        return DataBinding(HOSTED, lakebase_pin(rest))
    raise ValueError("unsupported PostgreSQL binding or environment policy")


def lakebase_pin(settings: object) -> LakebasePin:
    """The endpoint, host and database an operator approved. Exact fields only."""
    if not isinstance(settings, dict) or set(settings) != PIN_FIELDS:
        raise ValueError("unsupported PostgreSQL binding or environment policy")
    values = [settings[name] for name in ("host", "database", "endpoint")]
    if not all(isinstance(v, str) and v for v in values):
        raise ValueError("unsupported PostgreSQL binding or environment policy")
    return LakebasePin(*values)


def binding_settings(binding: DataBinding) -> dict[str, Any]:
    """The settings object the document must carry for `binding`: the inverse of
    `data_binding`, so admission can compare the whole binding for equality."""
    pin = binding.pin
    fields = (
        {}
        if pin is None
        else {"endpoint": pin.endpoint, "host": pin.host, "database": pin.database}
    )
    if binding.provider == HOSTED:
        shared = {"identity": SHARED} if binding.shared else {}
        return {"connection": "dsn" if pin is None else "lakebase", **fields, **shared}
    return fields


READERS: dict[str, Callable[[], str]] = {
    "PGHOST": lambda: os.environ["PGHOST"],
    "PGPORT": lambda: os.environ["PGPORT"],
    "PGDATABASE": lambda: os.environ["PGDATABASE"],
    "PGUSER": lambda: os.environ["PGUSER"],
    "PGPASSWORD": lambda: os.environ["PGPASSWORD"],
    "ENDPOINT_NAME": lambda: os.environ["ENDPOINT_NAME"],
    "DATABRICKS_CLIENT_ID": lambda: os.environ["DATABRICKS_CLIENT_ID"],
    "BATTEN_LAKEBASE_CA_FILE": lambda: os.environ["BATTEN_LAKEBASE_CA_FILE"],
    "BATTEN_DATABASE_URL": lambda: os.environ["BATTEN_DATABASE_URL"],
    "BATTEN_PROVISION_DATABASE_URL": lambda: os.environ[
        "BATTEN_PROVISION_DATABASE_URL"
    ],
    "BATTEN_PROVISION_USER": lambda: os.environ["BATTEN_PROVISION_USER"],
    "BATTEN_DATABASE_CONNECTIONS": lambda: os.environ["BATTEN_DATABASE_CONNECTIONS"],
}


def environment() -> dict[str, str]:
    """The variables a deployed app's database connection reads, those that are set."""
    values: dict[str, str] = {}
    for name, read in READERS.items():
        try:
            values[name] = read()
        except KeyError:
            continue
    return values


def provisioning_connection(
    binding: DataBinding,
    env: Mapping[str, str] | None = None,
    *,
    credentials: LakebaseCredentials | None = None,
) -> HostedConnection:
    """The provisioning identity's connection. `BATTEN_PROVISION_DATABASE_URL` carries its
    own password. On Lakebase `BATTEN_PROVISION_USER` names the role instead, and the
    operator's workspace login mints a password for each connection."""
    env = environment() if env is None else env
    dsn, user = (
        env.get("BATTEN_PROVISION_DATABASE_URL"),
        env.get("BATTEN_PROVISION_USER"),
    )
    if dsn and user:
        raise ValueError(
            "set BATTEN_PROVISION_DATABASE_URL or BATTEN_PROVISION_USER, not both"
        )
    if dsn:
        return HostedConnection(require_tls_dsn(dsn))
    if binding.pin is None or not user:
        raise ValueError("BATTEN_PROVISION_DATABASE_URL is not set")
    pin, port = binding.pin, env.get("PGPORT", "5432")
    if not port.isdecimal():
        raise ValueError("PGPORT must be an integer")
    return lakebase_connection(
        LakebaseEndpoint(pin.host, int(port), pin.database, user, pin.endpoint),
        credentials or LakebaseCredentials(pin.endpoint),
        root_cert=env.get("BATTEN_LAKEBASE_CA_FILE") or None,
    )


def provisioning_dsn(binding: DataBinding | None = None) -> str:
    """`provisioning_connection` as a connection string for a step that connects at once."""
    return provisioning_connection(binding or DataBinding()).fresh_dsn()


def connection_for(
    binding: DataBinding,
    env: Mapping[str, str] | None = None,
    *,
    credentials: LakebaseCredentials | None = None,
    max_concurrent: int = 8,
) -> HostedConnection:
    """The runtime connection. Lakebase reads only the approved endpoint variables; a DSN
    deployment reads `BATTEN_DATABASE_URL`. Refusals name the variable."""
    env = environment() if env is None else env
    if binding.pin is None:
        if "BATTEN_DATABASE_URL" not in env:
            raise ValueError("BATTEN_DATABASE_URL is not set")
        found = dsn_connection(env["BATTEN_DATABASE_URL"])
        return replace(found, max_concurrent=max_concurrent)
    endpoint = LakebaseEndpoint.from_environment(env, pinned=binding.pin)
    credentials = credentials or LakebaseCredentials(endpoint.endpoint)
    found = lakebase_connection(
        endpoint, credentials, root_cert=env.get("BATTEN_LAKEBASE_CA_FILE") or None
    )
    return replace(found, max_concurrent=max_concurrent)
