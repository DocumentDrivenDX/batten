from __future__ import annotations

import multiprocessing
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.lakebase import LakebaseEndpoint, LakebasePin
from batten.tether import provision_agent_store
from batten.umf_postgres.hosted import (
    HostedConnection,
    connection_failure,
    lakebase_connection,
)
from hosted_fixtures import lakebase_fake
from lakebase_fake import (
    APP,
    ENDPOINT,
    PLATFORM_OWNER,
    PROJECT_OWNER,
    PROVISIONER,
    SUPERUSER,
    LakebaseFake,
    main,
)

pytestmark = pytest.mark.integration


def connection(
    fake: LakebaseFake, database: str, **changes: Any
) -> tuple[HostedConnection, Any]:
    pin = LakebasePin(fake.host, database, ENDPOINT)
    endpoint = LakebaseEndpoint(fake.host, fake.proxy.port, database, APP, pin.endpoint)
    credentials = fake.credentials()
    return lakebase_connection(
        endpoint, credentials, root_cert=str(fake.ca)
    ), credentials


def select_one(hosted: HostedConnection) -> int:
    with hosted.session() as db:
        row = db.execute("SELECT 1").fetchone()
    assert row is not None
    return int(row[0])


def test_verify_full_against_the_fake_ca(lakebase_fake: LakebaseFake) -> None:
    with lakebase_fake.database() as name:
        hosted, _ = connection(lakebase_fake, name)
        assert select_one(hosted) == 1
        with hosted.session() as db:
            assert db.pgconn.ssl_in_use


def refusal(fake: LakebaseFake, name: str, host: str, root: str | None) -> str:
    endpoint = LakebaseEndpoint(host, fake.proxy.port, name, APP, ENDPOINT)
    hosted = lakebase_connection(endpoint, fake.credentials(), root_cert=root)
    with pytest.raises(psycopg.OperationalError) as refused:
        hosted.connect()
    return connection_failure(refused.value)


def test_a_certificate_that_does_not_verify_or_name_the_host_is_refused_and_named(
    lakebase_fake: LakebaseFake,
) -> None:
    fake = lakebase_fake
    with fake.database() as name:
        unverified = refusal(fake, name, fake.host, None)
        mismatch = refusal(fake, name, "127.0.0.1", str(fake.ca))
    assert unverified.startswith("database_certificate_unverified: ")
    assert mismatch.startswith("database_certificate_host_mismatch: ")
    assert not any(h in unverified + mismatch for h in ("localhost", "127.0.0.1"))


def test_a_cleartext_connection_is_refused_by_the_server(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        password = lakebase_fake.mint(ENDPOINT)
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(
                f"host=localhost port={lakebase_fake.proxy.port} dbname={name} "
                f"user={APP} password={password} sslmode=disable"
            )


def test_each_call_may_use_a_new_password(lakebase_fake: LakebaseFake) -> None:
    with lakebase_fake.database() as name:
        start = lakebase_fake.mints
        hosted, credentials = connection(lakebase_fake, name)
        assert select_one(hosted) == 1
        credentials.invalidate()
        assert select_one(hosted) == 1
        assert lakebase_fake.mints == start + 2


def test_an_open_connection_survives_a_password_change(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        hosted, credentials = connection(lakebase_fake, name)
        with hosted.session() as db:
            credentials.invalidate()
            lakebase_fake.mint(ENDPOINT)
            assert db.execute("SELECT 1").fetchone() == (1,)


def test_a_stale_password_invalidates_once_and_retries(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        hosted, credentials = connection(lakebase_fake, name)
        assert select_one(hosted) == 1
        lakebase_fake.mint(ENDPOINT)
        before = lakebase_fake.mints
        assert select_one(hosted) == 1
        assert lakebase_fake.mints == before + 1


def test_a_suspended_compute_is_ridden_out(lakebase_fake: LakebaseFake) -> None:
    with lakebase_fake.database() as name:
        hosted, _ = connection(lakebase_fake, name)
        with hosted.session() as db:
            assert db.execute("SELECT 1").fetchone() == (1,)
        lakebase_fake.suspend(refuse=2)
        assert select_one(hosted) == 1


def test_a_query_in_flight_ends_when_the_compute_suspends(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        hosted, _ = connection(lakebase_fake, name)
        ended = threading.Event()

        def wait() -> None:
            with hosted.session() as db:
                started.set()
                try:
                    db.execute("SELECT pg_sleep(60)")
                except psycopg.OperationalError:
                    ended.set()
                    raise

        started = threading.Event()
        with ThreadPoolExecutor(1) as pool:
            waiting = pool.submit(wait)
            assert started.wait(10)
            lakebase_fake.suspend(refuse=0)
            assert ended.wait(10)
            assert waiting.exception() is not None


def test_a_cold_start_beyond_the_budget_is_not_connected(
    lakebase_fake: LakebaseFake,
) -> None:
    from batten.umf_postgres.hosted import NotConnected

    with lakebase_fake.database() as name:
        hosted, _ = connection(lakebase_fake, name)
        lakebase_fake.suspend(refuse=10)
        with pytest.raises(NotConnected):
            with hosted.session():
                pytest.fail("no session")
        lakebase_fake.proxy.refuse = 0


def attributes(fake: LakebaseFake, role: str) -> tuple[bool, bool, bool, bool, bool]:
    with psycopg.connect(fake.admin) as db:
        row = db.execute(
            "SELECT rolsuper, rolcanlogin, rolcreaterole, rolcreatedb, rolreplication"
            " FROM pg_roles WHERE rolname = %s",
            (role,),
        ).fetchone()
    assert row is not None
    return row


def test_the_platform_roles_are_made_as_the_platform_makes_them(
    lakebase_fake: LakebaseFake,
) -> None:
    fake = lakebase_fake
    assert attributes(fake, PROVISIONER) == (False, True, True, True, False)
    assert attributes(fake, SUPERUSER) == (False, False, True, True, False)
    assert attributes(fake, PLATFORM_OWNER)[:2] == (True, True)
    with fake.database():
        assert fake.project_owner() == PROJECT_OWNER
        owner_roles = project_owner_memberships(fake)
    assert owner_roles == [("databricks_superuser",), ("pg_read_all_data",)]


def project_owner_memberships(fake: LakebaseFake) -> list[tuple[object, ...]]:
    with psycopg.connect(fake.admin) as db:
        owner_member_of = db.execute(
            "SELECT g.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid"
            " JOIN pg_roles r ON r.oid = m.member WHERE r.rolname = %s ORDER BY 1",
            (PROJECT_OWNER,),
        ).fetchall()
    return owner_member_of


def test_databricks_create_role_makes_a_bare_login_and_says_so(
    lakebase_fake: LakebaseFake,
) -> None:
    fake = lakebase_fake
    with fake.database() as name:
        with psycopg.connect(fake.provisioning_dsn(name), autocommit=True) as db:
            db.execute("CREATE EXTENSION databricks_auth")
            for kind, role in (
                ("USER", "fabricated_person"),
                ("SERVICE_PRINCIPAL", "sp"),
            ):
                answer = db.execute(
                    "SELECT databricks_create_role(%s, %s)", (role, kind)
                ).fetchone()
                assert answer == ("Role created successfully.",)
                assert attributes(fake, role) == (False, True, False, False, False)
                memberships = db.execute(
                    "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r"
                    " ON r.oid = m.member WHERE r.rolname = %s",
                    (role,),
                ).fetchone()
                assert memberships == (0,)
            with pytest.raises(psycopg.errors.RaiseException):
                db.execute("SELECT databricks_create_role('x', 'ROBOT')")


def test_a_minted_token_signs_in_and_an_expired_one_does_not_end_a_session(
    lakebase_fake: LakebaseFake,
) -> None:
    fake = lakebase_fake
    with fake.database() as name:
        token = fake.mint(APP, lifetime=300)
        with psycopg.connect(fake.conninfo(name, APP) + f" password={token}") as open_:
            fake.mint(APP, lifetime=-1)
            assert open_.execute("SELECT 1").fetchone() == (1,)
            token = fake.mint(APP, lifetime=-1)
            with pytest.raises(psycopg.OperationalError):
                psycopg.connect(fake.conninfo(name, APP) + f" password={token}")
            assert open_.execute("SELECT 2").fetchone() == (2,)
        fresh = fake.mint(APP)
        with psycopg.connect(fake.conninfo(name, APP) + f" password={fresh}") as again:
            assert again.execute("SELECT 3").fetchone() == (3,)


def test_the_durability_profile_is_explicit_and_the_agent_store_accepts_it(
    lakebase_fake: LakebaseFake,
) -> None:
    import asyncio

    fake = lakebase_fake
    with psycopg.connect(fake.admin) as db:
        shown = [
            db.execute(f"SHOW {setting}").fetchone()
            for setting in ("fsync", "full_page_writes", "synchronous_commit")
        ]
    assert shown == [("off",), ("off",), ("on",)]
    with fake.database() as name:
        asyncio.run(
            provision_agent_store(
                fake.provisioning_dsn(name),
                runtime_role=APP,
                lakebase_endpoint=ENDPOINT,
            )
        )


def test_attach_resource_adds_replication_and_names_the_login(
    lakebase_fake: LakebaseFake,
) -> None:
    environment = lakebase_fake.attach_resource("fabricated-client-id")
    assert environment["PGUSER"] == "fabricated-client-id"
    assert environment["PGPORT"] == str(lakebase_fake.proxy.port)
    assert attributes(lakebase_fake, "fabricated-client-id") == (
        False,
        True,
        False,
        False,
        True,
    )


def test_a_process_starts_writes_its_environment_and_stops() -> None:
    with tempfile.TemporaryDirectory(prefix="bt-") as folder:
        state = Path(folder) / "state"
        process = multiprocessing.get_context("spawn").Process(
            target=main, args=(["up", "--state", str(state)],)
        )
        process.start()
        try:
            for _ in range(4000):
                if (state / "env").exists() or not process.is_alive():
                    break
                time.sleep(0.1)
            text = (state / "env").read_text()
            for key in (
                "PGHOST=",
                "PGPORT=",
                "ENDPOINT_NAME=",
                "BATTEN_LAKEBASE_CA_FILE=",
            ):
                assert key in text
            assert "5432" not in text.split("PGPORT=")[1].split("\n")[0]
            assert main(["down", "--state", str(state)]) == 0
            process.join(30)
            assert process.exitcode == 0
            assert not (state / "env").exists()
        finally:
            if process.is_alive():
                process.kill()


__all__ = ["lakebase_fake"]
