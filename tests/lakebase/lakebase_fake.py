from __future__ import annotations

import argparse
import os
import secrets
import shlex
import shutil
import signal
import socket
import ssl
import subprocess
import threading
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import LiteralString, cast

import psycopg
import trustme
from batten.lakebase import LakebaseCredentials
from pgserver.postgres_server import POSTGRES_BIN_PATH
from psycopg import sql

APP = "batten_app_login"
PROVISIONER = "batten_provisioner"
PROVISIONER_PASSWORD = "provisioner-password-for-the-fake"
ENDPOINT = "projects/fake/branches/main/endpoints/primary"
SUPERUSER = "databricks_superuser"
PLATFORM_OWNER = "databricks_platform_owner"
PROJECT_OWNER = "batten_project_owner"
EXTENSION_SOURCE = Path(__file__).parent / "databricks_auth"
PLATFORM_ADMIN, PLATFORM_GATEWAY, PLATFORM_READER = (
    "platform_admin",
    "platform_gateway",
    "platform_reader_16408",
)
DURABILITY = ("fsync=off", "full_page_writes=off", "synchronous_commit=on")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


SSL_REQUEST = bytes.fromhex("0000000804d2162f")


class TlsProxy:
    def __init__(self, target: int, context: ssl.SSLContext) -> None:
        self.target, self.context, self.refuse, self.accepted = target, context, 0, 0
        self._listener = socket.socket()
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(64)
        self.port: int = self._listener.getsockname()[1]
        self._stop = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            self.accepted += 1
            if self.refuse > 0:
                self.refuse -= 1
                client.close()
                continue
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        try:
            if client.recv(8) != SSL_REQUEST:
                client.close()
                return
            client.sendall(b"S")
            secured = self.context.wrap_socket(client, server_side=True)
            upstream = socket.create_connection(("127.0.0.1", self.target))
        except (OSError, ssl.SSLError):
            client.close()
            return
        for source, sink in ((secured, upstream), (upstream, secured)):
            threading.Thread(
                target=self._pipe, args=(source, sink), daemon=True
            ).start()

    @staticmethod
    def _pipe(source: socket.socket, sink: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                sink.sendall(data)
        except OSError:
            pass
        finally:
            for end in (source, sink):
                try:
                    end.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    end.close()
                except OSError:
                    pass

    def close(self) -> None:
        self._stop.set()
        self._listener.close()


@dataclass
class LakebaseFake:
    root: Path
    port: int
    socket_dir: Path
    ca: Path
    proxy: TlsProxy
    baseline: set[str] = field(default_factory=set)
    mints: int = 0

    @property
    def host(self) -> str:
        return "localhost"

    @property
    def admin(self) -> str:
        return f"host={self.socket_dir} port={self.port} dbname=postgres user=postgres"

    def conninfo(self, database: str, user: str, port: int | None = None) -> str:
        return (
            f"host={self.host} port={port or self.proxy.port} dbname={database} "
            f"user={user} sslmode=verify-full sslrootcert={self.ca}"
        )

    def provisioning_dsn(self, database: str) -> str:
        return (
            self.conninfo(database, PROVISIONER) + f" password={PROVISIONER_PASSWORD}"
        )

    def mint(
        self,
        principal: str,
        role: str | None = None,
        lifetime: float | None = None,
    ) -> str:
        if role is None:
            role = APP if principal.startswith("projects/") else principal
        self.mints += 1
        password = secrets.token_urlsafe(24)
        expiry = datetime.now(UTC) + timedelta(seconds=lifetime or 0)
        until = "infinity" if lifetime is None else expiry.isoformat()
        with psycopg.connect(self.admin, autocommit=True) as db:
            db.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {} VALID UNTIL {}").format(
                    sql.Identifier(role), sql.Literal(password), sql.Literal(until)
                )
            )
        return password

    def attach_resource(
        self, client_id: str, database: str = "postgres"
    ) -> dict[str, str]:
        with psycopg.connect(self.admin + " dbname=" + database, autocommit=True) as db:
            db.execute(
                "SELECT databricks_create_role(%s, 'SERVICE_PRINCIPAL') WHERE NOT EXISTS"
                " (SELECT 1 FROM pg_roles WHERE rolname = %s)",
                (client_id, client_id),
            )
            db.execute(
                sql.SQL("ALTER ROLE {} REPLICATION").format(sql.Identifier(client_id))
            )
        return {
            "PGHOST": self.host,
            "PGPORT": str(self.proxy.port),
            "PGDATABASE": database,
            "PGUSER": client_id,
            "PGSSLMODE": "verify-full",
            "PGSSLROOTCERT": str(self.ca),
        }

    def project_owner(self) -> str:
        with psycopg.connect(self.admin, autocommit=True) as db:
            db.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN PASSWORD {} IN ROLE {}, pg_read_all_data"
                ).format(
                    sql.Identifier(PROJECT_OWNER),
                    sql.Literal(secrets.token_urlsafe(8)),
                    sql.Identifier(SUPERUSER),
                )
            )
        return PROJECT_OWNER

    def platform_connection(
        self, database: str
    ) -> psycopg.Connection[tuple[object, ...]]:
        return psycopg.connect(
            self.admin.replace("user=postgres", f"user={PLATFORM_OWNER}")
            + f" dbname={database}",
            autocommit=True,
        )

    def imitate_the_platform(
        self, database: str, schema: str, functions: Sequence[str]
    ) -> None:
        grants = (
            f"GRANT ALL ON ALL SEQUENCES IN SCHEMA %1$I TO {PLATFORM_ADMIN}",
            f"GRANT SELECT ON ALL TABLES IN SCHEMA %1$I TO {PLATFORM_GATEWAY},"
            f" {PLATFORM_READER}; GRANT ALL ON ALL TABLES IN SCHEMA %1$I TO"
            f" {PLATFORM_ADMIN} WITH GRANT OPTION",
            f"GRANT USAGE ON SCHEMA %1$I TO {PLATFORM_GATEWAY}, {PLATFORM_READER}",
        )
        with self.platform_connection(database) as db:
            for role in (PLATFORM_ADMIN, PLATFORM_GATEWAY, PLATFORM_READER):
                db.execute(
                    f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN;"
                    " EXCEPTION WHEN duplicate_object THEN NULL; END $$"
                )
            for name, statements in zip(functions, grants, strict=True):
                function = (
                    f"CREATE OR REPLACE FUNCTION {name} RETURNS event_trigger"
                    " LANGUAGE plpgsql SECURITY DEFINER AS $$ BEGIN"
                    f" IF tg_tag LIKE 'CREATE%' AND to_regnamespace('{schema}')"
                    f" IS NOT NULL THEN EXECUTE format('{statements}', '{schema}');"
                    " END IF; END $$"
                )
                db.execute(sql.SQL(cast("LiteralString", function)))
            db.execute("CREATE EXTENSION IF NOT EXISTS vector")
            db.execute(
                sql.SQL("GRANT ALL ON SCHEMA public TO {}").format(
                    sql.Identifier(PROVISIONER)
                )
            )

    def credentials(self) -> LakebaseCredentials:
        return LakebaseCredentials(ENDPOINT, generate=self.mint)

    @contextmanager
    def provisioner(self) -> Generator[LakebaseCredentials, None, None]:
        try:
            yield LakebaseCredentials(
                ENDPOINT, generate=lambda endpoint: self.mint(endpoint, PROVISIONER)
            )
        finally:
            with psycopg.connect(self.admin, autocommit=True) as db:
                db.execute(
                    sql.SQL("ALTER ROLE {} PASSWORD {} VALID UNTIL 'infinity'").format(
                        sql.Identifier(PROVISIONER), sql.Literal(PROVISIONER_PASSWORD)
                    )
                )

    def suspend(self, refuse: int = 2) -> None:
        with psycopg.connect(self.admin, autocommit=True) as db:
            db.execute(
                "SELECT pg_terminate_backend(pid, 10000) FROM pg_stat_activity "
                "WHERE usename <> 'postgres' AND pid <> pg_backend_pid()"
            )
        self.proxy.refuse = refuse

    def stop_database(self) -> None:
        subprocess.run(
            [
                str(POSTGRES_BIN_PATH / "pg_ctl"),
                "-D",
                str(self.root / "data"),
                "stop",
                "-m",
                "immediate",
            ],
            check=True,
            capture_output=True,
        )

    @contextmanager
    def database(self) -> Generator[str, None, None]:
        name = "app_" + secrets.token_hex(4)
        with psycopg.connect(self.admin, autocommit=True) as db:
            db.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(name), sql.Identifier(PROVISIONER)
                )
            )
        try:
            yield name
        finally:
            with psycopg.connect(self.admin, autocommit=True) as db:
                db.execute(
                    sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                        sql.Identifier(name)
                    )
                )
                rows = db.execute("SELECT rolname FROM pg_roles").fetchall()
                for (role,) in rows:
                    if role not in self.baseline and not role.startswith("pg_"):
                        db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

    def close(self) -> None:
        self.proxy.close()
        subprocess.run(
            [
                str(POSTGRES_BIN_PATH / "pg_ctl"),
                "-D",
                str(self.root / "data"),
                "stop",
                "-m",
                "fast",
            ],
            capture_output=True,
        )


def start(root: Path) -> LakebaseFake:
    bin_path = POSTGRES_BIN_PATH
    authority = trustme.CA()
    certificate = authority.issue_cert("localhost")
    ca = root / "ca.pem"
    authority.cert_pem.write_to_path(ca)
    server_cert, server_key = root / "server.crt", root / "server.key"
    certificate.cert_chain_pems[0].write_to_path(server_cert)
    certificate.private_key_pem.write_to_path(server_key)
    server_key.chmod(0o600)
    data, sockets = root / "data", root / "sock"
    sockets.mkdir(mode=0o700)
    subprocess.run(
        [
            str(bin_path / "initdb"),
            "-D",
            str(data),
            "-U",
            "postgres",
            "-E",
            "UTF8",
            "--auth-local=trust",
            "--auth-host=scram-sha-256",
        ],
        check=True,
        capture_output=True,
    )
    port = free_port()
    (data / "pg_hba.conf").write_text(
        "local all all trust\nhost all all 127.0.0.1/32 scram-sha-256\n"
    )
    extensions = root / "extensions"
    shutil.copytree(EXTENSION_SOURCE, extensions / "extension")
    settings = [
        f"unix_socket_directories={sockets}",
        f"extension_control_path={extensions}:$system",
        "listen_addresses=127.0.0.1",
        "password_encryption=scram-sha-256",
        *DURABILITY,
    ]
    options = shlex.join([
        "-p",
        str(port),
        *(part for item in settings for part in ("-c", item)),
    ])
    subprocess.run(
        [
            str(bin_path / "pg_ctl"),
            "-D",
            str(data),
            "-l",
            str(root / "log"),
            "-w",
            "-o",
            options,
            "start",
        ],
        check=True,
        capture_output=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(server_cert, server_key)
    fake = LakebaseFake(root, port, sockets, ca, TlsProxy(port, context))
    with psycopg.connect(fake.admin, autocommit=True) as db:
        db.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(APP), sql.Literal(secrets.token_urlsafe(8))
            )
        )
        db.execute(
            sql.SQL("CREATE ROLE {} LOGIN CREATEROLE CREATEDB PASSWORD {}").format(
                sql.Identifier(PROVISIONER), sql.Literal(PROVISIONER_PASSWORD)
            )
        )
        db.execute(
            sql.SQL("CREATE ROLE {} NOLOGIN CREATEROLE CREATEDB").format(
                sql.Identifier(SUPERUSER)
            )
        )
        db.execute(
            sql.SQL("CREATE ROLE {} LOGIN SUPERUSER").format(
                sql.Identifier(PLATFORM_OWNER)
            )
        )
        db.execute("CREATE EXTENSION databricks_auth")
        fake.baseline = {r for (r,) in db.execute("SELECT rolname FROM pg_roles")}
    return fake


def environment(fake: LakebaseFake, database: str) -> dict[str, str]:
    return {
        "PGHOST": fake.host,
        "PGPORT": str(fake.proxy.port),
        "PGDATABASE": database,
        "ENDPOINT_NAME": ENDPOINT,
        "BATTEN_LAKEBASE_CA_FILE": str(fake.ca),
        "BATTEN_PROVISION_DATABASE_URL": fake.provisioning_dsn(database),
    }


def up(state: Path) -> int:
    state.mkdir(parents=True, exist_ok=True)
    root = state / "c"
    root.mkdir()
    stopping = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stopping.set())
    fake = start(root)
    try:
        with psycopg.connect(fake.admin, autocommit=True) as db:
            db.execute(
                sql.SQL("CREATE DATABASE app OWNER {}").format(
                    sql.Identifier(PROVISIONER)
                )
            )
        fake.project_owner()
        (state / "pid").write_text(str(os.getpid()))
        lines = "".join(
            f"{key}={shlex.quote(value)}\n"
            for key, value in environment(fake, "app").items()
        )
        pending = state / "env.pending"
        pending.write_text(lines)
        pending.rename(state / "env")
        stopping.wait()
    finally:
        fake.close()
        for name in ("env", "pid"):
            (state / name).unlink(missing_ok=True)
        shutil.rmtree(root, ignore_errors=True)
    return 0


def down(state: Path) -> int:
    pid_file = state / "pid"
    if not pid_file.exists():
        return 0
    pid = int(pid_file.read_text())
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pid_file.unlink(missing_ok=True)
    deadline = time.monotonic() + 30
    while pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    (state / "env").unlink(missing_ok=True)
    return 0 if not pid_file.exists() else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lakebase_fake")
    parser.add_argument("command", choices=("up", "down"))
    parser.add_argument("--state", type=Path, required=True)
    arguments = parser.parse_args(argv)
    return (up if arguments.command == "up" else down)(arguments.state)


@contextmanager
def cluster() -> Generator[LakebaseFake, None, None]:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="batten-tls-") as directory:
        fake = start(Path(directory))
        try:
            yield fake
        finally:
            fake.close()


if __name__ == "__main__":
    raise SystemExit(main())
