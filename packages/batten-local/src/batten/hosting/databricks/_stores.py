"""The PostgreSQL store family on a deployed Databricks host: which components exist, how the
host opens them from the admitted deployment, and how an operator provisions them."""

from __future__ import annotations

import argparse
import base64
import binascii
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from batten.governed import Executor
from batten.postgres import (
    Component,
    ConnectionSource,
    SourceSettings,
    StoreFamily,
    migrate,
)
from batten.postgres.audit import COMPONENT as AUDIT
from batten.postgres.audit import PostgresAudit
from batten.postgres.identity import COMPONENT as IDENTITY
from batten.postgres.identity import PostgresPins
from batten.postgres.messaging import COMPONENT as MESSAGING
from batten.postgres.model import COMPONENT as MODEL
from batten.postgres.notify import COMPONENT as NOTIFY
from batten.postgres.permissions import COMPONENT as PERMISSIONS
from batten.postgres.platform import COMPONENT as PLATFORM
from batten.postgres.realtime import COMPONENT as REALTIME
from batten.postgres.services import COMPONENT as SERVICES
from batten.postgres.settings import COMPONENT as SETTINGS
from batten.postgres.settings import PostgresSettings
from batten.postgres.transfers import COMPONENT as TRANSFERS
from batten.postgres.vector import COMPONENT as VECTOR
from batten.umf_postgres.hosted import HostedConnection, connected

from ._agent_store import provision_agent_schema
from ._deployment import Deployment
from ._documents import user_id

if TYPE_CHECKING:
    from ._capabilities import DatabricksBindings

# Each provider adds its component here as it is built; a component the admission grammar
# names but this table lacks is refused before serving.
COMPONENTS: Mapping[str, Component] = {
    "permissions": PERMISSIONS,
    "notify": NOTIFY,
    "realtime": REALTIME,
    "services": SERVICES,
    "vector": VECTOR,
    "messaging": MESSAGING,
    "platform": PLATFORM,
    "settings": SETTINGS,
    "audit": AUDIT,
    "model": MODEL,
    "transfers": TRANSFERS,
    "identity": IDENTITY,
}
MIN_KEY_BYTES = 32


def needs_key(deployment: Deployment) -> bool:
    """Whether the host builds the permission ledger, which needs `BATTEN_LEDGER_KEY`."""
    plan = deployment.stores
    return plan is not None and "permissions" in plan.components


def durable_audit(
    deployment: Deployment, family: StoreFamily | None
) -> Callable[[Mapping[str, object]], Awaitable[None]] | None:
    """Where the host commits each audit frame, when the stores binding lists `audit`."""
    plan = deployment.stores
    if family is None or plan is None or "audit" not in plan.components:
        return None
    return PostgresAudit(family.source, family.scope).append


async def roster_pins(
    deployment: Deployment, family: StoreFamily | None
) -> PostgresPins | None:
    """The login pins, when the stores binding lists `identity`, with the roster's own written
    first. They are written also where no group admits, so that somebody who leaves the roster
    later is still pinned when a group may admit people."""
    plan = deployment.stores
    if family is None or plan is None or "identity" not in plan.components:
        return None
    pins = PostgresPins(family.source, family.scope)
    await pins.pin_roster({
        subject: user_id(str(entry["id"]))
        for subject, entry in deployment.identities.items()
        if subject.startswith("user:")
    })
    return pins


def with_settings(
    bindings: DatabricksBindings | None,
    deployment: Deployment,
    family: StoreFamily | None,
) -> DatabricksBindings | None:
    """Attach person_settings only when more than one warehouse is offered.

    One warehouse stays the configured id even if `settings` is listed, so a settings
    outage or an old row cannot block that app. Offering more than one warehouse
    without the component is refused: there is nowhere to keep a choice.
    """
    if bindings is None:
        return None
    plan = deployment.stores
    listed = family is not None and plan is not None and "settings" in plan.components
    governed = bindings.governed
    offered = tuple(getattr(governed, "offered", ()) or ())
    if len(offered) > 1 and not listed:
        raise ValueError("warehouse choice needs the stores binding to list settings")
    if (
        len(offered) < 2
        or not listed
        or family is None
        or not hasattr(governed, "with_choices")
    ):
        return bindings
    store = PostgresSettings(family.source, family.scope)
    attached = cast("Any", governed).with_choices(store)
    built = replace(bindings, governed=cast("Executor", attached))
    object.__setattr__(built, "host_ledger", bindings.host_ledger)
    object.__setattr__(built, "host_realtime", bindings.host_realtime)
    return built


def ledger_key(raw: str) -> bytes:
    """Decode `BATTEN_LEDGER_KEY` (base64url, at least 32 bytes). Refusals name the variable,
    never its value."""
    try:
        key = base64.urlsafe_b64decode(raw.strip() + "=" * (-len(raw.strip()) % 4))
    except (binascii.Error, ValueError):
        raise ValueError("BATTEN_LEDGER_KEY is not base64url") from None
    if len(key) < MIN_KEY_BYTES:
        raise ValueError("BATTEN_LEDGER_KEY is shorter than 32 bytes")
    return key


def components_of(deployment: Deployment) -> list[Component]:
    plan = deployment.stores
    if plan is None:
        return []
    missing = [name for name in plan.components if name not in COMPONENTS]
    if missing:
        raise ValueError(f"store component not available: {missing[0]}")
    return [COMPONENTS[name] for name in plan.components]


@asynccontextmanager
async def store_family(
    deployment: Deployment,
    dsn: str,
    password: Callable[[], Awaitable[str]] | None = None,
    max_connections: int = 8,
) -> AsyncGenerator[StoreFamily | None, None]:
    """Open the family for the admitted deployment (None when it declares none). Refuses
    unless every migration is installed; never migrates."""
    plan = deployment.stores
    if plan is None:
        yield None
        return
    source = ConnectionSource(
        SourceSettings(conninfo=dsn, schema=plan.schema, max_size=max_connections),
        password=password,
    )
    try:
        await source.prepare(components_of(deployment))
        yield StoreFamily(source, deployment.artifact.id)
    finally:
        await source.aclose()


async def provision_stores(
    deployment: Deployment,
    administrator: HostedConnection | str,
    logins: Sequence[str],
    *,
    adopt_roles: bool = False,
    platform_extensions: Sequence[str] = (),
) -> dict[str, int]:
    """Create or upgrade the schema, roles and tables the stores binding declares, as the
    provisioning identity, with a password asked for when it connects. `logins` may then
    run store code. An agent schema, when the binding names one, comes last."""
    plan = deployment.stores
    if plan is None:
        raise ValueError("deployment declares no stores")
    admin = connected(administrator)
    installed = await migrate(
        admin.conninfo,
        plan.schema,
        logins,
        components_of(deployment),
        password=admin.async_password,
        adopt_roles=adopt_roles,
        private_extensions=deployment.data.tables,
        platform_extensions=platform_extensions,
    )
    await provision_agent_schema(deployment, admin, logins)
    return installed


def migrate_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="batten-databricks stores-migrate")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("--login", action="append", default=[], required=True)
    parser.add_argument("--adopt-roles", action="store_true")
    parser.add_argument(
        "--platform-extension",
        action="append",
        default=[],
        metavar="NAME",
        help="the platform owns this extension's functions: leave every role able to "
        "execute them",
    )
    return parser.parse_args(argv)
