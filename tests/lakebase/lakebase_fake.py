"""A PostgreSQL 18 cluster made to behave like Lakebase for the parts Batten depends on.

- TLS only on TCP, with a throwaway CA and a server certificate for `localhost`, so a
  `verify-full` client must trust the CA. pgserver's PostgreSQL is built without SSL, so a
  small proxy answers the protocol's SSL request, terminates TLS and forwards to the cluster
  on a plain loopback port; a client that does not ask for TLS is dropped.
- Password login (SCRAM) for the application's role, whose password is replaced by every
  credential the fake mints. Expiry is enforced at login only: a new password invalidates the
  previous one for new connections and leaves open connections alone.
- `fsync` and `full_page_writes` are off, as Lakebase reports them (its storage layer makes
  writes durable).
- A non-superuser provisioner that owns the database and has CREATEROLE, as the operator
  would on Lakebase (no superuser, no `databricks_superuser`).
- `suspend()` ends every session and makes the next connects fail, which models a compute that
  scaled to zero and is waking up. It is a model, not evidence about Lakebase timing.

This is a stated exception to AGENTS.md: TLS and password login cannot use a Unix socket, so
the cluster listens on an ephemeral loopback port (never 5432). The administrator connects over
the Unix socket."""

from __future__ import annotations

import secrets
import socket
import ssl
import subprocess
import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
import trustme
from batten.lakebase import LakebaseCredentials
from pgserver.postgres_server import POSTGRES_BIN_PATH
from psycopg import sql

APP = "batten_app_login"
PROVISIONER = "batten_provisioner"
PROVISIONER_PASSWORD = "provisioner-password-for-the-fake"
ENDPOINT = "projects/fake/branches/main/endpoints/primary"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


SSL_REQUEST = bytes.fromhex("0000000804d2162f")


class TlsProxy:
    """Terminates TLS in front of the cluster; the next `refuse` connections are closed
    unanswered."""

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
                client.close()  # Lakebase requires TLS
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
                    # The other direction's thread may be reading `end`. On Linux a close
                    # alone would then not reach the peer, which would wait for ever.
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
        """Superuser over the Unix socket: the fake's own control channel."""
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

    def mint(self, _endpoint: str, role: str = APP) -> str:
        """The fake's `generate_database_credential`: a new password for `role`, by default
        the application's login."""
        self.mints += 1
        password = secrets.token_urlsafe(24)
        with psycopg.connect(self.admin, autocommit=True) as db:
            db.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
        return password

    def credentials(self) -> LakebaseCredentials:
        return LakebaseCredentials(ENDPOINT, generate=self.mint)

    @contextmanager
    def provisioner(self) -> Generator[LakebaseCredentials, None, None]:
        """Minted passwords for the provisioner; its fixed password returns afterwards."""
        try:
            yield LakebaseCredentials(
                ENDPOINT, generate=lambda endpoint: self.mint(endpoint, PROVISIONER)
            )
        finally:
            with psycopg.connect(self.admin, autocommit=True) as db:
                db.execute(
                    sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                        sql.Identifier(PROVISIONER), sql.Literal(PROVISIONER_PASSWORD)
                    )
                )

    def suspend(self, refuse: int = 2) -> None:
        """End every application session and wait until each is gone; the next `refuse`
        connection attempts fail."""
        with psycopg.connect(self.admin, autocommit=True) as db:
            db.execute(
                "SELECT pg_terminate_backend(pid, 10000) FROM pg_stat_activity "
                "WHERE usename <> 'postgres' AND pid <> pg_backend_pid()"
            )
        self.proxy.refuse = refuse

    def stop_database(self) -> None:
        """The cluster goes away; connects are refused."""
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
        """A fresh database owned by the provisioner; roles it created are dropped after."""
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
    options = (
        f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories={sockets} "
        "-c password_encryption=scram-sha-256 -c fsync=off -c full_page_writes=off"
    )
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
            sql.SQL("CREATE ROLE {} LOGIN CREATEROLE PASSWORD {}").format(
                sql.Identifier(PROVISIONER), sql.Literal(PROVISIONER_PASSWORD)
            )
        )
        fake.baseline = {r for (r,) in db.execute("SELECT rolname FROM pg_roles")}
    return fake


@contextmanager
def cluster() -> Generator[LakebaseFake, None, None]:
    """One fake for a test session."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="batten-tls-") as directory:
        fake = start(Path(directory))
        try:
            yield fake
        finally:
            fake.close()
