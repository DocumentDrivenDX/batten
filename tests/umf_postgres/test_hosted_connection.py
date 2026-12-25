from __future__ import annotations

from pathlib import Path
from typing import Any

import certifi
import psycopg
import pytest
from batten.hosting.databricks._unreached import unreached
from batten.lakebase import LakebaseCredentials, LakebaseEndpoint, LakebaseError
from batten.umf_postgres.hosted import (
    HostedConnection,
    NotConnected,
    connection_failure,
    dsn_connection,
    lakebase_connection,
)
from psycopg.conninfo import conninfo_to_dict

TLS = "host=db.example.net dbname=app user=u sslmode=verify-full"


ERRORS: dict[str, type[psycopg.OperationalError]] = {
    "down": psycopg.OperationalError,
    "28P01": psycopg.errors.InvalidPassword,
    "57P03": psycopg.errors.CannotConnectNow,
    "57P01": psycopg.errors.AdminShutdown,
}


class Opener:
    def __init__(self, *outcomes: str | None) -> None:
        self.outcomes, self.passwords = list(outcomes), []
        self.calls = 0

    def __call__(self, conninfo: str, **kwargs: Any) -> Any:
        self.calls += 1
        self.passwords.append(kwargs.get("password"))
        outcome = self.outcomes.pop(0) if self.outcomes else "ok"
        if outcome != "ok":
            raise ERRORS[outcome or "down"]("connection failed")
        return object()


def hosted(opener: Opener, **changes: Any) -> tuple[HostedConnection, list[float]]:
    waits: list[float] = []
    counter = iter(range(1, 100))
    connection = HostedConnection(
        TLS,
        changes.pop("password", lambda: f"pw{next(counter)}"),
        changes.pop("invalidate", None),
        opener=opener,
        sleep=waits.append,
        **changes,
    )
    return connection, waits


def test_the_password_is_asked_for_on_every_attempt() -> None:
    opener = Opener("down", "down", "ok")
    connection, waits = hosted(opener)
    connection.connect()
    assert opener.passwords == ["pw1", "pw2", "pw3"]
    assert len(waits) == 2 and 0.2 <= waits[0] <= 0.3 and 0.8 <= waits[1] <= 1.2


def test_attempts_are_bounded_and_the_last_error_is_raised() -> None:
    opener = Opener("down", "down", "down", "down")
    connection, _ = hosted(opener)
    with pytest.raises(psycopg.OperationalError):
        connection.connect()
    assert opener.calls == 3


def test_a_server_error_is_not_retried() -> None:
    opener = Opener("57P01")
    connection, waits = hosted(opener)
    with pytest.raises(psycopg.OperationalError):
        connection.connect()
    assert opener.calls == 1 and waits == []


def test_a_server_that_is_starting_is_retried() -> None:
    opener = Opener("57P03", "ok")
    connection, _ = hosted(opener)
    connection.connect()
    assert opener.calls == 2


def test_a_rejected_password_invalidates_once_and_retries() -> None:
    invalidated: list[int] = []
    opener = Opener("28P01", "ok")
    connection, waits = hosted(opener, invalidate=lambda: invalidated.append(1))
    connection.connect()
    assert invalidated == [1] and opener.calls == 2 and waits == [0.0]


def test_a_rejection_reported_only_in_the_message_is_recognised() -> None:
    invalidated: list[int] = []

    class Opens(Opener):
        def __call__(self, conninfo: str, **kwargs: Any) -> Any:
            self.calls += 1
            if self.calls == 1:
                raise psycopg.OperationalError(
                    'FATAL:  password authentication failed for user "u"'
                )
            return object()

    opener = Opens()
    connection, _ = hosted(opener, invalidate=lambda: invalidated.append(1))
    connection.connect()
    assert invalidated == [1] and opener.calls == 2


@pytest.mark.parametrize(
    "message",
    [
        "ERROR:  OAuth: User is not authorized",
        "ERROR:  Provided authentication token is not a valid JWT encoding",
    ],
)
def test_the_lakebase_rejection_messages_invalidate_and_retry_once(
    message: str,
) -> None:
    invalidated: list[int] = []

    class Opens(Opener):
        def __call__(self, conninfo: str, **kwargs: Any) -> Any:
            self.calls += 1
            if self.calls == 1:
                raise psycopg.OperationalError(f"connection failed: {message}")
            return object()

    opener = Opens()
    connection, _ = hosted(opener, invalidate=lambda: invalidated.append(1))
    connection.connect()
    assert invalidated == [1] and opener.calls == 2


def test_a_second_rejection_is_final() -> None:
    invalidated: list[int] = []
    opener = Opener("28P01", "28P01", "ok")
    connection, _ = hosted(opener, invalidate=lambda: invalidated.append(1))
    with pytest.raises(psycopg.OperationalError):
        connection.connect()
    assert invalidated == [1] and opener.calls == 2


def test_a_static_password_dsn_passes_no_password() -> None:
    opener = Opener()
    connection = HostedConnection(TLS, opener=opener, sleep=lambda _s: None)
    connection.connect()
    assert opener.passwords == [None]


def test_a_dsn_without_verify_full_is_refused_before_connecting() -> None:
    opener = Opener()
    connection = HostedConnection(
        "host=h dbname=d sslmode=require", opener=opener, sleep=lambda _s: None
    )
    with pytest.raises(ValueError, match="verify-full"):
        connection.connect()
    assert opener.calls == 0
    with pytest.raises(ValueError, match="verify-full"):
        dsn_connection("host=h dbname=d")


def test_the_lakebase_conninfo_has_verify_full_and_no_password() -> None:
    endpoint = LakebaseEndpoint(
        "db.example.net", 5432, "appdb", "client-1", "projects/p"
    )
    credentials = LakebaseCredentials("projects/p", generate=lambda _e: "tok")
    connection = lakebase_connection(endpoint, credentials)
    options = conninfo_to_dict(connection.conninfo)
    assert options["sslmode"] == "verify-full"
    assert "password" not in options and "tok" not in connection.conninfo
    assert (options["host"], options["dbname"], options["user"]) == (
        "db.example.net",
        "appdb",
        "client-1",
    )
    assert options["sslrootcert"] == certifi.where()


ENDPOINT = LakebaseEndpoint("db.example.net", 5432, "appdb", "client-1", "projects/p")
CREDENTIALS = LakebaseCredentials("projects/p", generate=lambda _e: "tok")


def test_the_operators_ca_file_replaces_the_default_roots(tmp_path: Path) -> None:
    bundle = tmp_path / "ca.pem"
    bundle.write_text("fabricated\n")
    pinned = lakebase_connection(ENDPOINT, CREDENTIALS, root_cert=str(bundle))
    assert conninfo_to_dict(pinned.conninfo)["sslrootcert"] == str(bundle)


def test_a_missing_or_unreadable_bundle_refuses_and_never_falls_back(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "absent.pem"
    with pytest.raises(ValueError, match=rf"bundle {missing} cannot be read"):
        lakebase_connection(ENDPOINT, CREDENTIALS, root_cert=str(missing))
    with pytest.raises(ValueError, match="cannot be read"):
        lakebase_connection(ENDPOINT, CREDENTIALS, root_cert=str(tmp_path))


@pytest.mark.parametrize(
    "said",
    [
        "SSL error: certificate verify failed",
        'root certificate file "/x.pem" does not exist',
        "could not load system root certificate paths: no such file",
    ],
)
def test_a_certificate_that_does_not_verify_is_named_in_the_start_refusal(
    said: str,
) -> None:
    error = psycopg.OperationalError(f"connection to server failed: {said}")
    assert connection_failure(error).startswith("database_certificate_unverified: ")
    assert unreached(error).startswith("stopped: database_certificate_unverified: ")
    plain = psycopg.OperationalError("connection to server failed: timeout expired")
    assert connection_failure(plain) == "database_unavailable (no SQLSTATE)"


@pytest.mark.parametrize(
    "said",
    [
        'server certificate for "db.example.net" does not match host name "db.example.org"',
        'server certificate for "a.example.net" (and 2 other names) does not match host '
        'name "db.example.org"',
        "could not get server's host name from server certificate",
    ],
)
def test_a_certificate_for_another_host_is_named_without_the_names(said: str) -> None:
    error = psycopg.OperationalError(f"connection to server failed: {said}")
    named = connection_failure(error)
    assert named.startswith("database_certificate_host_mismatch: ")
    assert "example" not in named and "example" not in unreached(error)


def test_other_certificate_messages_are_not_taken_for_a_host_mismatch() -> None:
    error = psycopg.OperationalError(
        'certificate does not match private key file "/k.pem": key values mismatch'
    )
    assert connection_failure(error) == "database_unavailable (no SQLSTATE)"


def test_a_failed_connect_in_a_session_is_not_connected() -> None:
    opener = Opener("57P01")
    connection, _ = hosted(opener)
    with pytest.raises(NotConnected):
        with connection.session():
            pytest.fail("no session")


def test_a_credential_failure_is_not_connected_either() -> None:
    def broken() -> str:
        raise LakebaseError

    connection, _ = hosted(Opener(), password=broken)
    with pytest.raises(NotConnected):
        with connection.session():
            pytest.fail("no session")


def test_errors_inside_the_block_are_the_callers() -> None:
    closed: list[bool] = []

    class Open:
        def __enter__(self) -> Open:
            return self

        def __exit__(self, *_: object) -> None:
            closed.append(True)

    def opener(*_a: Any, **_k: Any) -> Any:
        return Open()

    connection = HostedConnection(TLS, opener=opener, sleep=lambda _s: None)
    with pytest.raises(KeyError):
        with connection.session():
            raise KeyError("mine")
    assert closed == [True]
