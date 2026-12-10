"""Installing Truss and accepting a graph catalog: an operator step."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from batten.graph import (
    GraphSpec,
)

from ._catalog import MODULE
from ._host import Connect, _assembly, _open, _prepare, _truss, _unwrap


@dataclass(frozen=True)
class GraphRoles:
    """The NOLOGIN roles Truss reads and writes the graph module through. Role names are
    shared by the whole cluster, so pick names that fit the deployment."""

    reader: str = "batten_graph_reader"
    writer: str = "batten_graph_writer"


def _refusal(installed: object) -> str:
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
    return f"{message} ({', '.join(context)})" if context else message


def provision_graph(
    spec: GraphSpec,
    *,
    admin: Connect,
    login: Connect,
    login_role: str,
    roles: GraphRoles = GraphRoles(),
    bun: str = "bun",
) -> None:
    """Install Truss in the `truss` schema, accept the graph's catalog and let `login_role`
    write it. Run once on a database without a Truss installation, by an operator; `admin` must be able to create the Truss
    roles and schema and `login` connects as `login_role`. Roles are created if missing.

    On Lakebase (PostgreSQL 18.7) Truss 0.0.58 refuses the install with `third_party_grant`."""
    from psycopg import sql

    truss, _, _ = _truss()
    first = _open(admin)
    try:
        host, assembly, tx = _assembly(first)
        installed = _unwrap(assembly.install_in_transaction(tx), "install")
        registrar = getattr(installed, "registrar_role", None)
        if registrar is None:
            # One installation per database; upgrading one is Truss's own operation.
            raise ValueError(_refusal(installed))
        host.detach()
        first.commit()
    finally:
        first.close()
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
