from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from batten.hosting.databricks import _permissions_cli as cli
from batten.hosting.databricks._deployment import Deployment
from batten.permissions import (
    Approver,
    Draft,
    Event,
    Ledger,
    Listed,
    PermissionsError,
    Policy,
)
from batten.permissions.sqlite import SqliteEventStore

SHA = "c" * 64
AT = datetime(2026, 12, 1, tzinfo=UTC)
ME = ("--as", "user:ops@example.com")
HOST = Draft("egress/host/api.example.com", {"methods": ["GET"]}, True, "external")
MODEL = Draft("model/alias/answer", {"structured": True}, True, "data")
SECRET = Draft("secrets/use/crm-api", {}, True, "credential")
EXTRA = Draft("jobs/run-as/nightly", {}, True, "standing")
OPERATOR = Approver("user:ops@example.com", frozenset({"operator"}))


class Failing(SqliteEventStore):
    def __init__(self, path: Path, allowed: int, error: BaseException) -> None:
        super().__init__(path)
        self.allowed, self.error = allowed, error

    async def append(self, expected: int, events: Sequence[Event]) -> None:
        if self.allowed <= 0:
            raise self.error
        self.allowed -= 1
        await super().append(expected, events)


def ledger(path: Path) -> Ledger:
    return Ledger(SqliteEventStore(path), Policy(), lambda: AT)


def failing(path: Path, allowed: int, error: BaseException) -> Ledger:
    return Ledger(Failing(path, allowed, error), Policy(), lambda: AT)


async def submitted(path: Path, *drafts: Draft) -> Ledger:
    found = ledger(path)
    await found.submit(
        "desk",
        "r2",
        SHA,
        drafts,
        requested_by="databricks-host",
        authors=("user:author@example.com",),
    )
    await found.submit("other", "r1", SHA, [HOST], requested_by="databricks-host")
    return found


def expect(tmp_path: Path, *keys: str) -> Path:
    path = tmp_path / "expected.json"
    path.write_text(json.dumps({"requests": [{"key": k} for k in keys]}))
    return path


async def release(
    found: Ledger,
    expected: Path,
    *extra: str,
    release: cli.Release = ("desk", "r2"),
    shown: list[dict[str, object]] | None = None,
) -> tuple[int, list[dict[str, object]]]:
    argv = ["approve-release", "app.bab", "deployment", *ME, "--expect", str(expected)]
    args = cli.parser().parse_args([*argv, *extra])
    sink = [] if shown is None else shown
    lines = await cli.apply(found, args, release, sink.append)
    assert sink == lines
    return cli.exit_code(args.command, lines), lines


def by_key(lines: list[dict[str, object]]) -> dict[object, tuple[object, ...]]:
    return {
        (d["application"], d["key"]): (d["status"], d.get("reason"))
        for d in lines
        if "request" in d
    }


async def statuses(found: Ledger, application: str = "desk") -> dict[str, str]:
    return {i.request.key: i.status for i in await found.listing(application)}


async def test_approves_exactly_the_expected_requests_of_the_release(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST, MODEL)
    keys = expect(tmp_path, HOST.key, MODEL.key)
    code, lines = await release(found, keys, "--note", "release step")
    assert code == 0
    assert by_key(lines) == {
        ("desk", HOST.key): ("approved", None),
        ("desk", MODEL.key): ("approved", None),
    }
    assert lines[-1] == {
        "summary": True,
        "application": "desk",
        "revision": "r2",
        "found": 2,
        "dry_run": False,
        "approved": 2,
        "would_approve": 0,
        "left": 0,
        "failed": 0,
        "ended": 0,
        "not_requested": 0,
        "already_approved": 0,
        "other_pending": 1,
        "complete": True,
    }
    assert await statuses(found) == {HOST.key: "approved", MODEL.key: "approved"}
    assert await statuses(found, "other") == {HOST.key: "pending"}


async def test_another_revision_of_the_same_application_is_left(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST)
    code, lines = await release(
        found, expect(tmp_path, HOST.key), release=("desk", "r1")
    )
    assert code == 1
    assert lines[-1]["found"] == 0
    assert await statuses(found) == {HOST.key: "pending"}


async def test_an_unexpected_request_is_named_left_and_fails_the_run(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST, EXTRA)
    code, lines = await release(found, expect(tmp_path, HOST.key, "notify/channel/x"))
    assert code == 1
    assert by_key(lines)[("desk", EXTRA.key)] == ("left", "not_expected")
    assert {"key": "notify/channel/x", "status": "not_requested"} in lines
    assert lines[-1]["complete"] is False
    assert await statuses(found) == {HOST.key: "approved", EXTRA.key: "pending"}


async def test_a_credential_is_left_for_a_second_approver_and_named(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST, SECRET)
    keys = expect(tmp_path, HOST.key, SECRET.key)
    code, lines = await release(found, keys)
    assert code == 1
    assert by_key(lines)[("desk", SECRET.key)] == ("left", "needs_second_approver")
    again, lines = await release(found, keys)
    assert again == 1
    assert by_key(lines)[("desk", SECRET.key)] == ("left", "needs_second_approver")
    code, lines = await release(found, keys, "--as", "user:second@example.com")
    assert code == 0
    assert by_key(lines)[("desk", SECRET.key)] == ("approved", None)


async def test_a_failed_approval_stops_the_run_and_says_what_was_approved(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST, MODEL, EXTRA)
    await found.add_envelope("no-model", MODEL.key, "deny", OPERATOR)
    code, lines = await release(found, expect(tmp_path, HOST.key, MODEL.key, EXTRA.key))
    assert code == 1
    assert [(d["key"], d["status"], d.get("reason")) for d in lines[:3]] == [
        (HOST.key, "approved", None),
        (MODEL.key, "failed", "permission_denied"),
        (EXTRA.key, "left", "not_attempted"),
    ]
    assert (lines[-1]["approved"], lines[-1]["failed"], lines[-1]["left"]) == (1, 1, 1)
    assert await statuses(found) == {
        HOST.key: "approved",
        MODEL.key: "pending",
        EXTRA.key: "pending",
    }


async def test_an_author_of_the_release_approves_nothing(tmp_path: Path) -> None:
    found = await submitted(tmp_path / "p.db", HOST, MODEL)
    keys = expect(tmp_path, HOST.key, MODEL.key)
    code, lines = await release(found, keys, "--as", "user:author@example.com")
    assert code == 1
    assert by_key(lines)[("desk", HOST.key)] == ("failed", "approval_self")
    assert await statuses(found) == {HOST.key: "pending", MODEL.key: "pending"}


async def test_nothing_of_the_release_found_fails(tmp_path: Path) -> None:
    found = ledger(tmp_path / "p.db")
    code, lines = await release(found, expect(tmp_path, HOST.key))
    assert code == 1
    assert lines[-1]["found"] == 0 and lines[-1]["complete"] is False


async def test_an_expected_request_that_was_denied_is_named_and_fails_the_run(
    tmp_path: Path,
) -> None:
    found = ledger(tmp_path / "p.db")
    await found.add_envelope("no-model", MODEL.key, "deny", OPERATOR)
    await found.submit("desk", "r2", SHA, [HOST, MODEL], requested_by="databricks-host")
    code, lines = await release(found, expect(tmp_path, HOST.key, MODEL.key))
    assert code == 1
    assert by_key(lines) == {
        ("desk", HOST.key): ("approved", None),
        ("desk", MODEL.key): ("denied", "ended"),
    }
    assert (lines[-1]["ended"], lines[-1]["complete"]) == (1, False)


WIDER = Draft(HOST.key, {"methods": ["GET", "POST"]}, True, "external")


@pytest.mark.parametrize("way", ["deny envelope", "operator reject"])
async def test_an_approved_request_replaced_by_a_refused_one_is_not_approved(
    tmp_path: Path, way: str
) -> None:
    found = await submitted(tmp_path / "p.db", HOST)
    keys = expect(tmp_path, HOST.key)
    assert (await release(found, keys))[0] == 0
    if way == "deny envelope":
        await found.add_envelope("no-post", HOST.key, "deny", OPERATOR)
    await found.submit("desk", "r2", SHA, [WIDER], requested_by="databricks-host")
    if way == "operator reject":
        (wider,) = [i for i in await found.listing("desk") if i.status == "pending"]
        reject = [
            "reject",
            "app.bab",
            "deployment",
            wider.request.id,
            "--as",
            "user:second@example.com",
        ]
        await cli.apply(found, cli.parser().parse_args(reject))
    code, lines = await release(found, keys)
    assert code == 1
    assert by_key(lines) == {("desk", HOST.key): ("denied", "ended")}
    assert (lines[-1]["already_approved"], lines[-1]["ended"]) == (0, 1)
    assert (await found.grants("desk", "r2")).status(HOST.key) == "denied"


async def test_an_expected_request_withdrawn_from_the_release_is_ended(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST, MODEL)
    await found.submit("desk", "r2", SHA, [HOST], requested_by="databricks-host")
    code, lines = await release(found, expect(tmp_path, HOST.key, MODEL.key))
    assert code == 1
    assert by_key(lines)[("desk", MODEL.key)] == ("withdrawn", "ended")


async def test_an_expected_request_already_approved_is_counted(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST)
    keys = expect(tmp_path, HOST.key)
    await release(found, keys)
    code, lines = await release(found, keys)
    assert code == 0
    assert lines[-1]["already_approved"] == 1 and lines[-1]["approved"] == 0


async def test_a_conflict_with_other_writers_is_a_failure_not_a_second_approver(
    tmp_path: Path,
) -> None:
    await submitted(tmp_path / "p.db", HOST, MODEL)
    busy = failing(tmp_path / "p.db", 0, PermissionsError("approval_conflict"))
    code, lines = await release(busy, expect(tmp_path, HOST.key, MODEL.key))
    assert code == 1
    assert [(d["key"], d["status"], d.get("reason")) for d in lines[:2]] == [
        (HOST.key, "failed", "approval_conflict"),
        (MODEL.key, "left", "not_attempted"),
    ]


async def test_an_error_after_an_approval_prints_it_then_a_failure_and_the_summary(
    tmp_path: Path,
) -> None:
    await submitted(tmp_path / "p.db", HOST, MODEL)
    broken = failing(tmp_path / "p.db", 1, OSError("connection lost"))
    code, lines = await release(broken, expect(tmp_path, HOST.key, MODEL.key))
    assert code == 1
    assert [(d["key"], d["status"], d.get("reason")) for d in lines[:2]] == [
        (HOST.key, "approved", None),
        (MODEL.key, "failed", "ledger_unavailable"),
    ]
    assert len(lines) == 3
    assert (lines[2]["summary"], lines[2]["approved"], lines[2]["failed"]) == (
        True,
        1,
        1,
    )


async def test_approvals_are_shown_as_they_are_made_when_the_run_is_interrupted(
    tmp_path: Path,
) -> None:
    await submitted(tmp_path / "p.db", HOST, MODEL)
    stopped = failing(tmp_path / "p.db", 1, asyncio.CancelledError())
    shown: list[dict[str, object]] = []
    with pytest.raises(asyncio.CancelledError):
        await release(stopped, expect(tmp_path, HOST.key, MODEL.key), shown=shown)
    assert [(d["key"], d["status"]) for d in shown] == [(HOST.key, "approved")]


async def test_a_dry_run_refuses_an_author_as_the_real_run_would(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST, MODEL)
    keys = expect(tmp_path, HOST.key, MODEL.key)
    author = ("--as", "user:author@example.com")
    code, lines = await release(found, keys, *author, "--dry-run")
    assert code == 1
    assert [(d["key"], d["status"], d.get("reason")) for d in lines[:2]] == [
        (HOST.key, "failed", "approval_self"),
        (MODEL.key, "left", "not_attempted"),
    ]
    assert {e.kind for e in await found.events()} == {"requested"}


async def test_a_dry_run_counts_the_approvers_a_credential_needs(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST, SECRET)
    keys = expect(tmp_path, HOST.key, SECRET.key)
    code, lines = await release(found, keys, "--dry-run")
    assert code == 1
    assert by_key(lines)[("desk", SECRET.key)] == ("left", "needs_second_approver")
    await release(found, keys)
    code, lines = await release(found, keys, "--dry-run")
    assert by_key(lines)[("desk", SECRET.key)] == ("left", "needs_second_approver")
    second = ("--as", "user:second@example.com")
    code, lines = await release(found, keys, *second, "--dry-run")
    assert code == 0
    assert by_key(lines)[("desk", SECRET.key)] == ("would_approve", None)


async def test_a_dry_run_approves_nothing(tmp_path: Path) -> None:
    found = await submitted(tmp_path / "p.db", HOST, EXTRA)
    code, lines = await release(found, expect(tmp_path, HOST.key), "--dry-run")
    assert code == 1
    assert by_key(lines)[("desk", HOST.key)] == ("would_approve", None)
    assert by_key(lines)[("desk", EXTRA.key)] == ("left", "not_expected")
    assert await statuses(found) == {HOST.key: "pending", EXTRA.key: "pending"}
    events = await found.events()
    assert {e.kind for e in events} == {"requested"}


async def test_the_ledger_records_equal_approving_one_by_one(tmp_path: Path) -> None:
    keys = expect(tmp_path, HOST.key, MODEL.key, SECRET.key)
    at_once = await submitted(tmp_path / "a.db", HOST, MODEL, SECRET)
    await release(at_once, keys, "--note", "release step")
    one_by_one = await submitted(tmp_path / "b.db", HOST, MODEL, SECRET)
    for item in await one_by_one.listing("desk"):
        args = cli.parser().parse_args([
            "approve",
            "app.bab",
            "deployment",
            item.request.id,
            *ME,
            "--note",
            "release step",
        ])
        await cli.apply(one_by_one, args)
    assert [asdict(e) for e in await at_once.events(0, 100)] == [
        asdict(e) for e in await one_by_one.events(0, 100)
    ]


def _none(*_: object) -> Deployment:
    raise AssertionError


def test_the_command_takes_the_release_from_the_admitted_deployment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[object] = []

    async def run(
        args: object, dsn: str, keys: object, release: object, password: object
    ) -> int:
        seen.append(release)
        return 0

    monkeypatch.setattr(cli, "run", run)
    monkeypatch.setenv("BATTEN_LEDGER_KEY", "a" * 64)
    monkeypatch.setattr(cli, "ledger_key", lambda raw: b"k" * 32)
    artifact = SimpleNamespace(id="desk", digest="r2")
    checked: list[object] = []

    def session(
        bundle: Path, deployment: Path, admit: object, connect: object, **kept: object
    ) -> object:
        assert (bundle, deployment) == (Path("app.bab"), Path("deployment"))
        checked.append(kept)
        return SimpleNamespace(
            admitted=SimpleNamespace(artifact=artifact),
            connection=SimpleNamespace(conninfo="host=h", async_password=None),
        )

    monkeypatch.setattr(cli, "operator_session", session)
    argv = ["approve-release", "app.bab", "deployment", *ME, "--expect", "e.json"]
    assert cli.permissions_command(argv, _none) == 0
    assert seen == [("desk", "r2")]
    assert checked == [{"schema": "batten_store", "ledger": "default"}]

    def refused(*_: object, **__: object) -> object:
        raise ValueError("installation_mismatch: database")

    monkeypatch.setattr(cli, "operator_session", refused)
    assert cli.permissions_command(argv, _none) == 2
    assert seen == [("desk", "r2")]


async def test_an_expected_key_the_release_did_not_request_fails_after_approving(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", HOST)
    code, lines = await release(found, expect(tmp_path, HOST.key, MODEL.key))
    assert code == 1
    assert by_key(lines) == {("desk", HOST.key): ("approved", None)}
    assert {"key": MODEL.key, "status": "not_requested"} in lines
    assert (lines[-1]["approved"], lines[-1]["not_requested"]) == (1, 1)
    assert lines[-1]["complete"] is False
    assert await statuses(found) == {HOST.key: "approved"}


class Racing(Ledger):
    def __init__(self, path: Path, deny: bool) -> None:
        super().__init__(SqliteEventStore(path), Policy(), lambda: AT)
        self.deny, self.raced = deny, False

    async def listing(self, application: str | None = None) -> tuple[Listed, ...]:
        found = await super().listing(application)
        if not self.raced:
            self.raced = True
            if self.deny:
                await self.add_envelope("no-post", HOST.key, "deny", OPERATOR)
            await self.submit(
                "desk", "r2", SHA, [WIDER], requested_by="databricks-host"
            )
        return found


@pytest.mark.parametrize("deny", [False, True], ids=["replaced", "replaced and denied"])
async def test_a_request_changed_after_the_reading_is_not_approved_and_is_reported(
    tmp_path: Path, deny: bool
) -> None:
    inner = Racing(tmp_path / "p.db", deny)
    await inner.submit("desk", "r2", SHA, [HOST], requested_by="databricks-host")
    code, lines = await release(inner, expect(tmp_path, HOST.key))
    assert code == 1
    assert by_key(lines) == {("desk", HOST.key): ("failed", "approval_conflict")}
    assert (lines[-1]["failed"], lines[-1]["approved"]) == (1, 0)
    assert lines[-1]["complete"] is False
    assert "approved" not in (await statuses(inner)).values()


async def test_a_second_spelling_of_someone_who_decided_is_left_for_a_second_approver(
    tmp_path: Path,
) -> None:
    found = await submitted(tmp_path / "p.db", SECRET)
    keys = expect(tmp_path, SECRET.key)
    first = ("--as", "user:Ops@example.com")
    _, lines = await release(found, keys, *first)
    assert by_key(lines)[("desk", SECRET.key)] == ("left", "needs_second_approver")
    again = ("--as", "user:OPS@example.com")
    code, lines = await release(found, keys, *again)
    assert code == 1
    assert by_key(lines)[("desk", SECRET.key)] == ("left", "needs_second_approver")
