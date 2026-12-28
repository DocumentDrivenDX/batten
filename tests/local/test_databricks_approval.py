from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from batten.hosting.databricks.approval import (
    create_approval_app,
    database_of,
    forwarded_identify,
    load_approvers,
)
from batten.postgres.permissions import LedgerKeys
from starlette.requests import Request

HOST = "approvals.example.cloud.databricks.com"
TABLE = {"approvers": {"user:ana@example.com": {"id": "11@22", "roles": ["operator"]}}}


def written(tmp_path: Path, value: object = TABLE) -> tuple[Path, str]:
    path = tmp_path / "approvers.json"
    path.write_text(json.dumps(value))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def request(**headers: str) -> Request:
    raw = [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "headers": raw})


def test_the_table_is_read_only_if_it_is_the_pinned_file(tmp_path: Path) -> None:
    path, digest = written(tmp_path)
    assert load_approvers(path, digest).people["user:ana@example.com"]["id"] == "11@22"
    with pytest.raises(ValueError, match="differs"):
        load_approvers(path, "0" * 64)


@pytest.mark.parametrize(
    "entry",
    [
        {"id": "1", "roles": []},
        {"id": "1", "roles": ["root"]},
        {"id": "1", "roles": ["operator"], "groups": ["admins"]},
        {"roles": ["operator"]},
    ],
)
def test_an_entry_that_is_not_a_person_with_known_roles_is_refused(
    tmp_path: Path, entry: dict[str, object]
) -> None:
    path, digest = written(tmp_path, {"approvers": {"user:ana@example.com": entry}})
    with pytest.raises(ValueError, match="invalid entry"):
        load_approvers(path, digest)


async def test_only_the_tabled_person_behind_this_apps_host_is_known(
    tmp_path: Path,
) -> None:
    approvers = load_approvers(*written(tmp_path))
    identify = forwarded_identify(approvers, HOST)
    good = {
        "x_forwarded_email": "ana@example.com",
        "x_forwarded_user": "11@22",
        "x_forwarded_host": HOST,
    }
    assert await identify(request(**good)) == "user:ana@example.com"
    assert await identify(request(**{**good, "x_forwarded_user": "99@22"})) is None
    assert (
        await identify(request(**{**good, "x_forwarded_host": "other.example"})) is None
    )
    assert (
        await identify(request(**{**good, "x_forwarded_email": "bo@example.com"}))
        is None
    )


async def test_with_a_verifier_the_token_must_belong_to_the_person(
    tmp_path: Path,
) -> None:
    approvers = load_approvers(*written(tmp_path))

    async def workspace(token: str) -> tuple[str, str] | None:
        return {"mine": ("11", "ana@example.com"), "his": ("33", "bo@example.com")}.get(
            token
        )

    identify = forwarded_identify(approvers, HOST, workspace)
    base = {
        "x_forwarded_email": "ana@example.com",
        "x_forwarded_user": "11@22",
        "x_forwarded_host": HOST,
    }
    assert (
        await identify(request(**base, x_forwarded_access_token="mine"))
        == "user:ana@example.com"
    )
    assert await identify(request(**base, x_forwarded_access_token="his")) is None
    assert await identify(request(**base)) is None


def test_the_app_refuses_an_origin_that_is_not_the_canonical_https_one(
    tmp_path: Path,
) -> None:
    approvers = load_approvers(*written(tmp_path))
    keys = LedgerKeys(b"k" * 32)
    for origin in ("http://x.example.com", f"https://{HOST}/path", ""):
        with pytest.raises(ValueError, match="canonical"):
            create_approval_app(approvers, "host=x", origin, tmp_path / "audit", keys)
    app = create_approval_app(
        approvers, "host=x", f"https://{HOST}", tmp_path / "audit", keys
    )
    assert app.routes


PIN = {
    "endpoint": "projects/p/branches/b/endpoints/e",
    "host": "db.example.net",
    "database": "app",
}


def test_the_pinned_file_may_name_the_lakebase_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    approvers = load_approvers(*written(tmp_path, {**TABLE, "lakebase": PIN}))
    assert approvers.pin is not None and approvers.pin.host == "db.example.net"
    for name in ("BATTEN_DATABASE_URL", "PGPASSWORD", "PGPORT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "PGHOST": PIN["host"],
        "PGDATABASE": PIN["database"],
        "ENDPOINT_NAME": PIN["endpoint"],
        "PGUSER": "app-client",
        "DATABRICKS_CLIENT_ID": "app-client",
    }.items():
        monkeypatch.setenv(name, value)
    hosted = database_of(approvers)
    assert hosted.password is not None and "password" not in hosted.conninfo
    monkeypatch.setenv("PGHOST", "elsewhere.example.net")
    with pytest.raises(ValueError, match="PGHOST"):
        database_of(approvers)


def test_without_an_endpoint_the_approval_app_needs_the_database_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    approvers = load_approvers(*written(tmp_path))
    monkeypatch.delenv("BATTEN_DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="BATTEN_DATABASE_URL"):
        database_of(approvers)


@pytest.mark.parametrize("pin", [{}, {**PIN, "extra": "x"}, {**PIN, "host": ""}, "x"])
def test_a_malformed_endpoint_in_the_approvers_file_is_refused(
    tmp_path: Path, pin: object
) -> None:
    with pytest.raises(ValueError):
        load_approvers(*written(tmp_path, {**TABLE, "lakebase": pin}))


async def test_the_table_is_matched_without_letter_case_and_the_subject_stays_as_sent(
    tmp_path: Path,
) -> None:
    approvers = load_approvers(*written(tmp_path))
    identify = forwarded_identify(approvers, HOST)
    sent = {
        "x_forwarded_email": "Ana@Example.COM",
        "x_forwarded_user": "11@22",
        "x_forwarded_host": HOST,
    }
    assert await identify(request(**sent)) == "user:Ana@Example.COM"
    assert await approvers.roles.roles("user:Ana@Example.COM") == {"operator"}


def test_one_person_listed_in_two_spellings_is_refused(tmp_path: Path) -> None:
    twice = {
        "approvers": {
            "user:ana@example.com": {"id": "11@22", "roles": ["operator"]},
            "user:Ana@example.com": {"id": "33@22", "roles": ["operator"]},
        }
    }
    with pytest.raises(ValueError, match="listed twice"):
        load_approvers(*written(tmp_path, twice))


def test_an_approver_key_that_is_not_a_well_formed_principal_is_refused(
    tmp_path: Path,
) -> None:
    bad = {"approvers": {"User:ana@example.com": {"id": "1@2", "roles": ["operator"]}}}
    with pytest.raises(ValueError, match="User:ana@example.com"):
        load_approvers(*written(tmp_path, bad))


@pytest.mark.parametrize(
    ("key", "why"),
    [
        ("user:ana @example.com", "white space"),
        ("user:" + "a" * 130, "longer than 128"),
        ("user:", "names nobody"),
    ],
)
def test_an_approver_key_must_have_the_whole_form_not_only_the_prefix(
    tmp_path: Path, key: str, why: str
) -> None:
    bad = {"approvers": {key: {"id": "1@2", "roles": ["operator"]}}}
    with pytest.raises(ValueError, match=why):
        load_approvers(*written(tmp_path, bad))


def test_the_errors_name_the_entry_and_the_person_listed_twice(
    tmp_path: Path,
) -> None:
    broken = {"approvers": {"user:ana@example.com": {"id": "1", "roles": []}}}
    with pytest.raises(ValueError, match="invalid entry for 'user:ana@example.com'"):
        load_approvers(*written(tmp_path, broken))
    twice = {
        "approvers": {
            "user:ana@example.com": {"id": "1@2", "roles": ["operator"]},
            "user:ANA@example.com": {"id": "3@2", "roles": ["operator"]},
        }
    }
    with pytest.raises(ValueError, match="'user:ana@example.com' and 'user:ANA@"):
        load_approvers(*written(tmp_path, twice))


async def test_the_forwarded_email_equals_the_login_exactly(tmp_path: Path) -> None:
    """SD-022: the forwarded email equals the workspace login exactly, with no
    change of letter case, so the token check must not fold either side."""
    approvers = load_approvers(*written(tmp_path))

    async def workspace(token: str) -> tuple[str, str] | None:
        return ("11", "ana@example.com")

    identify = forwarded_identify(approvers, HOST, workspace)
    sent = {
        "x_forwarded_email": "Ana@Example.COM",
        "x_forwarded_user": "11@22",
        "x_forwarded_host": HOST,
        "x_forwarded_access_token": "mine",
    }
    assert await identify(request(**sent)) is None
    assert await identify(request(**{**sent, "x_forwarded_email": "ana@example.com"}))


@pytest.mark.parametrize(
    ("verified", "recorded"), [(False, "headers"), (True, "workspace")]
)
def test_the_app_records_how_its_mode_identified_the_approver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: bool, recorded: str
) -> None:
    from batten.hosting.databricks import approval

    seen: dict[str, object] = {}

    def capture(*args: object, **kwargs: object) -> object:
        seen.update(kwargs)
        return object()

    async def me(token: str) -> tuple[str, str] | None:
        return None

    monkeypatch.setattr(approval, "approval_app", capture)
    approval.create_approval_app(
        load_approvers(*written(tmp_path)),
        "host=x",
        f"https://{HOST}",
        tmp_path / "audit",
        LedgerKeys(b"k" * 32),
        verifier=me if verified else None,
    )
    assert seen["identity"] == recorded
