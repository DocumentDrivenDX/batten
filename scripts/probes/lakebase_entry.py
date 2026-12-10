"""Runs inside a Databricks serverless job: the `batten.lakebase` module against a real endpoint.

Arguments: the Unity Catalog volume directory holding `sources.tar.gz` and `config.json`
(`host`, `database`, `endpoint`). Prints one `RESULT name ok detail` line per check and exits 1
if any failed. The job runs as the operator, so the pin's user is that person, not an app."""

from __future__ import annotations

import json
import site
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
failures: list[str] = []


def result(name: str, ok: bool, detail: object = "") -> None:
    if not ok:
        failures.append(name)
    print(f"RESULT {'ok' if ok else 'FAIL'} {name} {detail}", flush=True)


def unpack(volume: Path) -> dict[str, str]:
    work = Path(tempfile.mkdtemp(prefix="batten-lakebase-"))
    with tarfile.open(volume / "sources.tar.gz") as archive:
        archive.extractall(work, filter="data")
    for source in ("batten-storage", "batten", "batten-local"):
        site.addsitedir(str(work / "packages" / source / "src"))
    config: dict[str, str] = json.loads((volume / "config.json").read_text())
    return config


def connection_checks(
    host: Any, credentials: Any, minted: list[float], user: str
) -> None:
    with host.session() as db:
        who = db.execute("select current_user").fetchone()
        tls = db.execute(
            "select version, cipher from pg_stat_ssl where pid = pg_backend_pid()"
        ).fetchone()
    result("verify-full connect", who == (user,), f"{tls}")
    result(
        "TLS 1.2 or later", tls is not None and tls[0] in ("TLSv1.2", "TLSv1.3"), tls
    )
    for _ in range(4):
        with host.session() as db:
            db.execute("select 1")
    result("one mint serves five connections", len(minted) == 1, len(minted))
    credentials.invalidate()
    with host.session() as db:
        db.execute("select 1")
    result("invalidate re-mints", len(minted) == 2, len(minted))


def rejection_checks(endpoint: Any, config: dict[str, str], real: str) -> None:
    import psycopg
    from batten.lakebase import LakebaseCredentials
    from batten.umf_postgres.hosted import lakebase_connection

    flipped = real[:-4] + ("AAAA" if real[-4:] != "AAAA" else "BBBB")
    seen: dict[str, tuple[str | None, str]] = {}
    for label, token in (("not a JWT", "not-a-token"), ("signature altered", flipped)):
        try:
            psycopg.connect(
                host=endpoint.host,
                dbname=endpoint.database,
                user=endpoint.user,
                password=token,
                sslmode="verify-full",
                sslrootcert=BUNDLE,
                connect_timeout=10,
            )
        except psycopg.OperationalError as error:
            seen[label] = (error.sqlstate, str(error))
    jwt, oauth = (
        seen.get("not a JWT", (None, "")),
        seen.get("signature altered", (None, "")),
    )
    result(
        "rejection messages: no SQLSTATE, 'not a valid JWT' and 'OAuth: User is not authorized'",
        jwt[0] is None
        and oauth[0] is None
        and "not a valid JWT" in jwt[1]
        and "OAuth: User is not authorized" in oauth[1],
        {k: v[0] for k, v in seen.items()},
    )
    calls: list[str] = []

    def stale(name: str) -> str:
        calls.append(name)
        return flipped if len(calls) == 1 else real

    retry = lakebase_connection(
        endpoint,
        LakebaseCredentials(config["endpoint"], generate=stale),
        root_cert=BUNDLE,
    )
    with retry.session() as db:
        db.execute("select 1")
    result("rejected password: invalidate and retry once", len(calls) == 2, len(calls))
    try:
        psycopg.connect(
            host=endpoint.host,
            dbname=endpoint.database,
            user=endpoint.user,
            password=real,
            sslmode="verify-full",
            sslrootcert="system",
            connect_timeout=10,
        ).close()
        result("sslrootcert=system (info)", True, "worked")
    except psycopg.OperationalError as error:
        result(
            "sslrootcert=system (info)", True, "refused: " + str(error).strip()[-60:]
        )


def mint_checks(client: Any, endpoint: str) -> None:
    expiry = client.postgres.generate_database_credential(endpoint=endpoint)
    seconds = getattr(expiry.expire_time, "seconds", None)
    left = None if seconds is None else seconds - time.time()
    result(
        "expire_time within 25 minutes to 2 hours",
        left is not None and 1500 < left < 7200,
        None if left is None else f"{left:.0f}s",
    )
    started, errors = time.monotonic(), 0
    for _ in range(40):
        try:
            client.postgres.generate_database_credential(endpoint=endpoint)
        except Exception as error:
            errors += 1
            print("mint error", type(error).__name__, str(error)[:80], flush=True)
    elapsed = time.monotonic() - started
    result("40 sequential mints", errors == 0, f"{elapsed:.1f}s, {errors} errors")


def main() -> int:
    config = unpack(Path(sys.argv[1]))
    from batten.lakebase import LakebaseCredentials, LakebaseEndpoint
    from batten.lakebase._credentials import workspace_generate
    from batten.umf_postgres.hosted import lakebase_connection
    from databricks.sdk import WorkspaceClient

    client = WorkspaceClient()
    user = str(client.current_user.me().user_name)
    endpoint = LakebaseEndpoint(
        config["host"], 5432, config["database"], user, config["endpoint"]
    )
    minted: list[float] = []

    def counted(name: str) -> str:
        started = time.monotonic()
        token = workspace_generate(name)
        minted.append(time.monotonic() - started)
        return token

    credentials = LakebaseCredentials(config["endpoint"], generate=counted)
    host = lakebase_connection(endpoint, credentials, root_cert=BUNDLE)
    connection_checks(host, credentials, minted, user)
    rejection_checks(endpoint, config, credentials.password_sync())
    mint_checks(client, config["endpoint"])
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    if code:  # the job runtime reports even SystemExit(0) as a failure
        raise SystemExit(code)
