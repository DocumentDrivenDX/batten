"""Runs inside a Databricks serverless job: the Truss graph provider against a Lakebase project.

Arguments: the Unity Catalog volume directory holding `sources.tar.gz` and `config.json`
(`host`, `database`, `endpoint`, `user`, optionally `runtime_user` and `runtime_password`).
Prints one `RESULT ok|FAIL name detail` line per check; a failure carries the verbatim error.
The job runs as the operator, who owns the Lakebase project, so the owner is that person."""

from __future__ import annotations

import asyncio
import json
import shutil
import site
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
failures: list[str] = []
lines: list[str] = []
STAMP = time.strftime("%H%M%S")
SPEC = {
    "graph": "probe",
    "node_types": {"person": {"name": "string"}, "task": {"title": "string"}},
    "edge_types": {"assigned": {"source": ["task"], "target": ["person"]}},
}
ROLES = ("bg_reader_probe", "bg_writer_probe")


def emit(line: str) -> None:
    """Print a line and append it to `out.txt` beside the config: a crash of the Python
    process (Truss's JavaScript engine can abort it) loses the job's own output."""
    print(line, flush=True)
    lines.append(line)
    # Rewritten whole: a Unity Catalog volume does not support appending.
    (Path(sys.argv[1]) / f"out-{STAMP}.txt").write_text("\n".join(lines) + "\n")


def result(name: str, ok: bool, detail: object = "") -> None:
    if not ok:
        failures.append(name)
    emit(f"RESULT {'ok' if ok else 'FAIL'} {name} {str(detail)[:900]}")


def now() -> datetime:
    return datetime.now(UTC)


def unpack(volume: Path) -> dict[str, str]:
    work = Path(tempfile.mkdtemp(prefix="batten-graph-"))
    with tarfile.open(volume / "sources.tar.gz") as archive:
        archive.extractall(work, filter="data")
    # pgserver-pg18 is a GitHub release wheel, not on PyPI. The hosted code only imports it
    # (batten.umf_postgres.local does); nothing here starts a local server.
    stub = work / "stubs" / "pgserver"
    stub.mkdir(parents=True)
    (stub / "__init__.py").write_text("")
    (stub / "postgres_server.py").write_text(
        "def get_server(*args, **kwargs):\n    raise RuntimeError('no local server in a job')\n"
    )
    site.addsitedir(str(work / "stubs"))
    for source in ("batten-storage", "batten", "batten-local"):
        site.addsitedir(str(work / "packages" / source / "src"))
    config: dict[str, str] = json.loads((volume / "config.json").read_text())
    return config


def find_bun() -> str:
    """`bun` on the path, else the executable the `pybun` wheel installed."""
    from importlib import metadata

    found = shutil.which("bun")
    if found:
        return found
    files = metadata.files("pybun") or []
    for item in files:
        if item.name == "bun":
            return str(item.locate())
    return "bun"


def connector(
    config: dict[str, str], user: str, password: str | None
) -> Callable[[], Any]:
    import psycopg
    from batten.lakebase._credentials import workspace_generate

    def connect() -> Any:
        token = password or workspace_generate(config["endpoint"])
        return psycopg.connect(
            host=config["host"],
            dbname=config["database"],
            user=user,
            password=token,
            sslmode="verify-full",
            sslrootcert=BUNDLE,
            connect_timeout=15,
        )

    return connect


def state(connect: Callable[[], Any], label: str) -> None:
    with connect() as db:
        schemas = [
            r[0]
            for r in db.execute(
                "select nspname from pg_namespace where nspname not like 'pg\\_%' "
                "and nspname <> 'information_schema' order by 1"
            )
        ]
        tables = db.execute(
            "select count(*) from pg_class c join pg_namespace n on n.oid=c.relnamespace "
            "where n.nspname='truss' and c.relkind='r'"
        ).fetchone()
        roles = [
            r[0]
            for r in db.execute(
                "select rolname from pg_roles where rolname like 'truss\\_%' "
                "or rolname like 'bg\\_%' order by 1"
            )
        ]
    emit(f"STATE {label} schemas={schemas} truss_tables={tables} roles={roles}")
    with connect() as db:
        acls = db.execute(
            "select nspname, nspacl::text from pg_namespace "
            "where nspname in ('public', 'truss') order by 1"
        ).fetchall()
        defaults = db.execute(
            "select defaclrole::regrole::text, defaclnamespace::regnamespace::text, "
            "defaclobjtype::text, defaclacl::text from pg_default_acl order by 1, 3"
        ).fetchall()
    emit(f"ACL {label} schema_acls={acls} default_acls={defaults}")


def provision(
    spec: Any,
    bun: str,
    owner: Callable[[], Any],
    login: Callable[[], Any],
    login_role: str,
    name: str = "provision_graph",
) -> bool:
    from batten.truss.graph import GraphRoles, provision_graph

    try:
        # A thread of its own: Truss runs a JavaScript engine that refuses a running loop.
        with ThreadPoolExecutor(1) as pool:
            installed = pool.submit(
                provision_graph,
                spec,
                admin=owner,
                login=login,
                login_role=login_role,
                roles=GraphRoles(*ROLES),
                bun=bun,
                tolerate_lakebase_platform_grantees=True,
            ).result()
    except BaseException as error:
        result(name, False, f"{type(error).__name__}: {error}")
        state(owner, f"after failed {name}")
        return False
    result(name, True, installed)
    state(owner, f"after {name}")
    return True


def runtime_role(config: dict[str, str], owner: Callable[[], Any]) -> Any:
    """A password login role other than the owner, made by the owner with a random password
    that lives in this process only. Returns (name, connect) or None."""
    import secrets

    from psycopg import sql

    name = f"bg_runtime_{secrets.token_hex(3)}"
    password = secrets.token_urlsafe(24)
    try:
        with owner() as db:
            db.autocommit = True
            db.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(name), sql.Literal(password)
                )
            )
        connect = connector(config, name, password)
        with connect() as db:
            who = db.execute("select current_user").fetchone()
    except BaseException as error:
        result(
            "a password login role other than the owner",
            False,
            f"{type(error).__name__}: {error}",
        )
        return None
    result("a password login role other than the owner", who == (name,), who)
    return name, password, connect


def reprovision(
    spec: Any,
    bun: str,
    owner: Callable[[], Any],
    login: Callable[[], Any],
    login_role: str,
) -> None:
    """A second `provision_graph` on the installed database: it is refused with
    `already_installed`, and the schema and the graph are as they were."""
    from batten.graph import Ref
    from batten.truss.graph import TrussGraphBackend

    name = "provision_graph again is refused and changes nothing"
    with owner() as db:
        before = db.execute(
            "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'truss'"
        ).fetchone()
    try:
        with ThreadPoolExecutor(1) as pool:
            pool.submit(provision_again, spec, bun, owner, login, login_role).result()
        result(name, False, "accepted")
        return
    except ValueError as error:
        refused = "already_installed" in str(error)
        detail = str(error)
    with owner() as db:
        after = db.execute(
            "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'truss'"
        ).fetchone()
    holder: list[Any] = []

    async def read() -> None:
        holder.append(
            await TrussGraphBackend(spec, login, bun=bun).get_node(Ref("person", "rt"))
        )

    aside(read())
    ok = refused and before == after and holder[0] is not None
    result(name, ok, f"{detail} objects {before}->{after}")


def provision_again(
    spec: Any,
    bun: str,
    owner: Callable[[], Any],
    login: Callable[[], Any],
    login_role: str,
) -> Any:
    from batten.truss.graph import GraphRoles, provision_graph

    return provision_graph(
        spec,
        admin=owner,
        login=login,
        login_role=login_role,
        roles=GraphRoles(*ROLES),
        bun=bun,
        tolerate_lakebase_platform_grantees=True,
    )


class Release:
    """Just what `graph_binding` reads of a deployment."""

    def __init__(self, declaration: dict[str, Any]) -> None:
        self.settings = {"graph_data": declaration}


async def runtime_checks(
    config: dict[str, str],
    spec: Any,
    bun: str,
    name: str,
    password: str,
    owner: Callable[[], Any],
) -> None:
    """The Databricks binding as the runtime role: it reads and writes the graph and cannot
    alter it."""
    from batten.graph import ABSENT, PutNode, Ref
    from batten.hosting.databricks._graph import graph_binding
    from psycopg import errors

    dsn = (
        f"postgresql://{name}@{config['host']}/{config['database']}"
        f"?sslmode=verify-full&sslrootcert={BUNDLE}"
    )
    release: Any = Release(SPEC)
    binding = graph_binding(release, dsn, password=lambda: password, bun=bun)
    backend = binding.backend
    await backend.apply(
        [PutNode("person", "rt", {"name": "R"}, ABSENT)], "rt", "probe", now()
    )
    node = await backend.get_node(Ref("person", "rt"))
    result(
        "binding: the runtime role writes and reads the graph", node is not None, node
    )
    connect = connector(config, name, password)
    with owner() as db:
        table = db.execute(
            "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'truss' and c.relkind = 'r' order by 1 limit 1"
        ).fetchone()
    target = f"truss.{table[0]}" if table else "truss.missing"
    for label, statement in (
        ("alter a Truss table", f"alter table {target} add column probe_x int"),
        ("drop a Truss table", f"drop table {target}"),
        ("create a table in the truss schema", "create table truss.probe_y (a int)"),
        ("drop the truss schema", "drop schema truss cascade"),
    ):
        with connect() as db:
            db.autocommit = True
            try:
                db.execute(statement)
                result(f"binding: the runtime role cannot {label}", False, "accepted")
            except errors.InsufficientPrivilege as error:
                result(
                    f"binding: the runtime role cannot {label}",
                    True,
                    str(error).strip()[:120],
                )
            except psycopg_error() as error:
                result(
                    f"binding: the runtime role cannot {label}",
                    False,
                    f"{type(error).__name__}: {error}",
                )


def psycopg_error() -> type[Exception]:
    import psycopg

    return psycopg.Error


async def operations(backend: Any) -> None:
    from batten.graph import (
        ABSENT,
        DeleteEdge,
        DeleteNode,
        GraphError,
        PutEdge,
        PutNode,
        Ref,
        at_version,
    )

    sam, t1 = Ref("person", "sam"), Ref("task", "t1")
    seed = [
        PutNode("person", "sam", {"name": "Sam"}, ABSENT),
        PutNode("task", "t1", {"title": "Ship"}, ABSENT),
        PutEdge("assigned", "e1", t1, sam),
    ]
    receipt = await backend.apply(seed, "seed", "probe", now())
    outcomes = [r.outcome for r in receipt.results]
    result("put nodes and an edge", outcomes == ["created"] * 3, outcomes)
    again = await backend.apply(seed, "seed", "probe", now())
    result("a repeated request id replays", again.replayed, again.revision)
    node = await backend.get_node(sam)
    result(
        "get node",
        node is not None and node.properties == {"name": "Sam"} and node.version == 1,
        node,
    )
    edge = await backend.get_edge(Ref("assigned", "e1"))
    result(
        "get edge", edge is not None and (edge.source, edge.target) == (t1, sam), edge
    )
    page = await backend.edges(sam, "in", "assigned", 10, None)
    result("traversal in", [e.id for e in page.edges] == ["e1"], page)
    out = await backend.edges(t1, "out", None, 10, None)
    result("traversal out", [e.id for e in out.edges] == ["e1"], out)
    conflicts = (
        (
            "put absent on an existing key",
            PutNode("person", "sam", {}, ABSENT),
            "key_exists",
        ),
        (
            "put at a stale version",
            PutNode("person", "sam", {}, at_version(5)),
            "version",
        ),
        ("delete a node that has edges", DeleteNode("person", "sam"), "has_edges"),
    )
    for label, change, detail in conflicts:
        try:
            await backend.apply([change], "k-" + detail, "probe", now())
            result(f"precondition conflict: {label}", False, "accepted")
        except GraphError as error:
            seen = f"{error.code}/{error.detail}"
            result(f"precondition conflict: {label}", error.detail == detail, seen)
    done = await backend.apply(
        [PutNode("task", "t1", {"title": "Done"}, at_version(1))], "upd", "probe", now()
    )
    versions = [(r.outcome, r.version) for r in done.results]
    result("update at the current version", versions == [("changed", 2)], versions)
    await backend.apply(
        [DeleteEdge("assigned", "e1", at_version(1)), DeleteNode("person", "sam")],
        "del",
        "probe",
        now(),
    )
    gone = await backend.get_node(sam)
    left = (await backend.edges(t1, "both", None, 10, None)).edges
    result("delete edge then node", gone is None and left == (), gone)


def main() -> int:
    import faulthandler

    # A SIGABRT leaves the job with no output: have Python write where it was to the volume.
    with open(Path(sys.argv[1]) / f"out-{STAMP}-fault.txt", "w") as fault:
        faulthandler.enable(file=fault, all_threads=True)
        return run()


def aside(coroutine: Any) -> None:
    """Run a coroutine in a thread of its own: the job's kernel already has a running loop."""
    with ThreadPoolExecutor(1) as pool:
        pool.submit(asyncio.run, coroutine).result()


def run() -> int:
    config = unpack(Path(sys.argv[1]))
    from batten.graph import parse_graph
    from batten.truss.graph import TrussGraphBackend

    spec = parse_graph(SPEC)
    bun = find_bun()
    version = subprocess.run([bun, "--version"], capture_output=True, text=True)
    seen = f"{bun} {version.stdout.strip()} {version.stderr.strip()}"
    result("bun on the host", version.returncode == 0, seen)
    owner = connector(config, config["user"], None)
    with owner() as db:
        row = db.execute(
            "select version(), current_user, current_setting('TimeZone')"
        ).fetchone()
    result("connect as the owner", row is not None, row)
    import psycopg
    from psycopg import pq
    from truss._runtime_profile import SERVER_VERSION

    with owner() as db:
        server = db.info.server_version
    emit(
        f"TUPLE psycopg={psycopg.__version__} {pq.__impl__} libpq={pq.version()} "
        f"server={server} truss_wants_server={SERVER_VERSION}"
    )
    state(owner, "before")
    runtime = runtime_role(config, owner)
    login, login_role = (runtime[2], runtime[0]) if runtime else (owner, config["user"])
    if not provision(spec, bun, owner, login, login_role):
        return 1
    backend = TrussGraphBackend(spec, login, bun=bun)
    try:
        aside(operations(backend))
    except BaseException as error:
        result("operations", False, f"{type(error).__name__}: {error}")
        return 1
    if runtime is None:
        return 1
    try:
        aside(runtime_checks(config, spec, bun, runtime[0], runtime[1], owner))
    except BaseException as error:
        result("binding", False, f"{type(error).__name__}: {error}")
        return 1
    reprovision(spec, bun, owner, login, login_role)
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    if code:  # the job runtime reports even SystemExit(0) as a failure
        raise SystemExit(code)
