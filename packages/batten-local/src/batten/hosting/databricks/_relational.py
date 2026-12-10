"""The `app-data` binding of a deployed host: which provider serves it and how it connects.

The pinned host document names the provider. For Lakebase it also names the endpoint, host
and database the app's service principal may mint credentials for, so an environment edit
cannot redirect the app."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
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
PROVIDERS = (PREPARED, PREPARED_LAKEBASE, HOSTED)
PIN_FIELDS = {"endpoint", "host", "database"}


@dataclass(frozen=True)
class DataBinding:
    """`pin` is set when the connection is Lakebase."""

    provider: str = PREPARED
    pin: LakebasePin | None = None

    @property
    def tables(self) -> bool:
        """Whether this binding is the `TablePort` provider (`HostedTables`)."""
        return self.provider == HOSTED


def data_binding(provider: object, settings: object) -> DataBinding:
    """The binding's provider and settings, or a refusal. Exact fields only."""
    if provider == PREPARED and settings == {}:
        return DataBinding()
    if provider == PREPARED_LAKEBASE:
        return DataBinding(PREPARED_LAKEBASE, _pin(settings))
    if provider == HOSTED and settings == {"connection": "dsn"}:
        return DataBinding(HOSTED)
    if (
        provider == HOSTED
        and isinstance(settings, dict)
        and settings.get("connection") == "lakebase"
    ):
        rest = {k: v for k, v in settings.items() if k != "connection"}
        return DataBinding(HOSTED, _pin(rest))
    raise ValueError("unsupported PostgreSQL binding or environment policy")


def _pin(settings: object) -> LakebasePin:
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
        return {"connection": "dsn" if pin is None else "lakebase", **fields}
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


def provisioning_dsn() -> str:
    """`BATTEN_PROVISION_DATABASE_URL`, which must use `verify-full`."""
    dsn = environment().get("BATTEN_PROVISION_DATABASE_URL")
    if dsn is None:
        raise ValueError("BATTEN_PROVISION_DATABASE_URL is not set")
    return require_tls_dsn(dsn)


def connection_for(
    binding: DataBinding,
    env: Mapping[str, str] | None = None,
    *,
    credentials: LakebaseCredentials | None = None,
) -> HostedConnection:
    """The runtime connection. Lakebase reads only the approved endpoint variables; a DSN
    deployment reads `BATTEN_DATABASE_URL`. Refusals name the variable."""
    env = environment() if env is None else env
    if binding.pin is None:
        if "BATTEN_DATABASE_URL" not in env:
            raise ValueError("BATTEN_DATABASE_URL is not set")
        return dsn_connection(env["BATTEN_DATABASE_URL"])
    endpoint = LakebaseEndpoint.from_environment(env, pinned=binding.pin)
    credentials = credentials or LakebaseCredentials(endpoint.endpoint)
    return lakebase_connection(
        endpoint, credentials, root_cert=env.get("BATTEN_LAKEBASE_CA_FILE") or None
    )
