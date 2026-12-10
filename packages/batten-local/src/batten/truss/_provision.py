"""Installing Truss and accepting a graph catalog: an operator step."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from batten.graph import (
    GraphSpec,
)

from ._catalog import MODULE
from ._host import Connect, _assembly, _open, _prepare, _truss, _unwrap
from ._lakebase import HINT, REASON, GraphInstall, lakebase_grantees

log = logging.getLogger("batten.truss")


@dataclass(frozen=True)
class GraphRoles:
    """The NOLOGIN roles Truss reads and writes the graph module through. Role names are
    shared by the whole cluster, so pick names that fit the deployment."""

    reader: str = "batten_graph_reader"
    writer: str = "batten_graph_writer"


def _refusal(installed: object, tolerating: bool = False) -> str:
    """The refusal's name and code, and for a third-party grant the role, object class and
    phase Truss reports: they say which grant to look at, and the code alone does not."""
    message = (
        f"Truss install refused: {type(installed).__name__} "
        f"{getattr(installed, 'code', None)}"
    )
    context = [
        f"{name}={value}"
        for name in ("role_name", "object_class", "phase")
        if (value := getattr(installed, name, None)) is not None
    ]
    message = f"{message} ({', '.join(context)})" if context else message
    if getattr(installed, "code", None) == "third_party_grant" and not tolerating:
        message = f"{message}. {HINT}"
    if getattr(installed, "code", None) == "already_installed":
        message = (
            f"{message}. Truss is already installed in this database; provision_graph is a "
            "one-time operator step and a re-run changes nothing"
        )
    return message


def _install(admin: Connect, tolerate_lakebase: bool) -> tuple[Any, tuple[str, ...]]:
    """Truss's install on its own transaction; the pending installation and the roles tolerated."""
    first = _open(admin)
    tolerated: tuple[str, ...] = ()
    try:
        if tolerate_lakebase:
            tolerated = lakebase_grantees(first)
        host, assembly, tx = _assembly(first)
        installed = _unwrap(
            assembly.install_in_transaction(tx, tolerated_grantees=tolerated), "install"
        )
        if getattr(installed, "registrar_role", None) is None:
            # One installation per database; upgrading one is Truss's own operation.
            raise ValueError(_refusal(installed, bool(tolerated)))
        host.detach()
        first.commit()
    finally:
        first.close()
    return installed, tolerated


def provision_graph(
    spec: GraphSpec,
    *,
    admin: Connect,
    login: Connect,
    login_role: str,
    roles: GraphRoles = GraphRoles(),
    bun: str = "bun",
    tolerate_lakebase_platform_grantees: bool = False,
) -> GraphInstall:
    """Install Truss in the `truss` schema, accept the graph's catalog and let `login_role`
    write it. Run once on a database without a Truss installation, by an operator; `admin` must be able to create the Truss
    roles and schema and `login` connects as `login_role`. Roles are created if missing.

    On Lakebase, Truss 0.0.58 refuses the install with `third_party_grant`, because Lakebase's
    event triggers grant on every new object to four platform roles.
    `tolerate_lakebase_platform_grantees=True` (off by default, never implied) names exactly
    those four, `databricks_reader_<oid>` and `databricks_writer_<oid>` with the oid of the
    connected database, to Truss's `tolerated_grantees`; it refuses where they do not all
    exist, and Truss still refuses any other role. The trade-off is in `_lakebase.TRADE_OFF`.
    Returns the installation and the roles tolerated, and logs them as `batten.truss`."""
    from psycopg import sql

    truss, _, _ = _truss()
    installed, tolerated = _install(admin, tolerate_lakebase_platform_grantees)
    registrar = installed.registrar_role
    _execute(
        admin,
        sql.SQL("GRANT {} TO {} WITH SET FALSE").format(
            sql.Identifier(registrar), sql.Identifier(login_role)
        ),
    )
    runtime = _open(login)
    try:
        host, assembly, tx = _assembly(runtime)
        prepared = _prepare(assembly, spec, bun)
        key = f"batten-graph-{spec.graph}"
        _unwrap(assembly.accept_in_transaction(tx, prepared, request_key=key), "accept")
        host.detach()
        runtime.commit()
    finally:
        runtime.close()
    for role in (roles.reader, roles.writer):
        _execute(
            admin,
            sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)),
            ignore_exists=True,
        )
    configured = _open(admin)
    try:
        host, assembly, tx = _assembly(configured)
        grant = truss.ModuleAccessGrant(spec.graph, MODULE, roles.reader, roles.writer)
        _unwrap(assembly.configure_module_access_in_transaction(tx, (grant,)), "access")
        host.detach()
        configured.commit()
    finally:
        configured.close()
    _execute(
        admin,
        sql.SQL("GRANT {} TO {} WITH SET FALSE").format(
            sql.Identifier(roles.writer), sql.Identifier(login_role)
        ),
    )
    _execute(
        admin,
        sql.SQL("REVOKE {} FROM {}").format(
            sql.Identifier(registrar), sql.Identifier(login_role)
        ),
    )
    if tolerated:
        log.warning("Truss install tolerated %s: %s", ", ".join(tolerated), REASON)
    return GraphInstall(
        str(getattr(installed, "installation_id", "")),
        tolerated,
        REASON if tolerated else None,
    )


def _execute(connect: Connect, statement: Any, ignore_exists: bool = False) -> None:
    from psycopg import errors

    connection = connect()
    try:
        connection.autocommit = True
        try:
            connection.execute(statement)
        except errors.DuplicateObject:
            if not ignore_exists:
                raise
    finally:
        connection.close()
