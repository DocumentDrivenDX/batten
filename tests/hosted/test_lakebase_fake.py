from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest
from batten.lakebase import LakebaseEndpoint, LakebasePin
from batten.umf_postgres.hosted import (
    HostedConnection,
    connection_failure,
    lakebase_connection,
)
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, ENDPOINT, LakebaseFake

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
    """The default roots do not hold the fake's private CA; with that CA, the certificate
    names `localhost` and not `127.0.0.1`. Neither refusal repeats a host name."""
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


__all__ = ["lakebase_fake"]
