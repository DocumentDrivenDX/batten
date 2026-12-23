from __future__ import annotations

from dataclasses import dataclass
from typing import Any

REASON = (
    "Lakebase platform event triggers grant on every new object to these roles; accepted "
    "because the operator set tolerate_lakebase_platform_grantees"
)

TRADE_OFF = (
    "Tolerating them means databricks_gateway and databricks_reader_<oid> can read every "
    "Truss table, databricks_writer_<oid> can create objects in the `truss` schema, and "
    "databricks_superuser holds those privileges with grant option, so a member of it can "
    "re-grant them to a third party after install; Truss does not re-check this at runtime. "
    "Truss still refuses any other role at install time. A login_role must not itself be a "
    "member of databricks_reader_<oid>, databricks_writer_<oid> or databricks_superuser, or "
    "it inherits these privileges regardless of its own grants"
)

HINT = (
    "On Lakebase, set tolerate_lakebase_platform_grantees=True on provision_graph to accept "
    "databricks_gateway, databricks_superuser, databricks_reader_<oid> and "
    f"databricks_writer_<oid> (<oid> is this database's). {TRADE_OFF}. It is off by default"
)


@dataclass(frozen=True)
class GraphInstall:
    installation_id: str
    tolerated_grantees: tuple[str, ...] = ()
    reason: str | None = None


def lakebase_grantees(connection: Any) -> tuple[str, ...]:
    row = connection.execute(
        "SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database()"
    ).fetchone()
    if row is None or type(row[0]) is not int or row[0] <= 0:
        raise ValueError("the current database's identity was not found")
    names = (
        "databricks_gateway",
        "databricks_superuser",
        f"databricks_reader_{row[0]}",
        f"databricks_writer_{row[0]}",
    )
    found = {
        r[0]
        for r in connection.execute(
            "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)",
            [list(names)],
        )
    }
    missing = [name for name in names if name not in found]
    if missing:
        raise ValueError(
            "tolerate_lakebase_platform_grantees is for a Lakebase database; "
            f"these platform roles do not exist here: {', '.join(missing)}"
        )
    return tuple(sorted(names))
