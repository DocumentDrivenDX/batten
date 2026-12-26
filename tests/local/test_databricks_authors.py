from __future__ import annotations

import sys
from pathlib import Path

import prepare_databricks_app
import pytest
from batten.hosting.databricks._authors import check_authors
from batten.hosting.databricks._capabilities import NoCredentials
from batten.hosting.databricks._composition import hosted_execution
from batten.hosting.databricks._deployment import Deployment
from batten.hosting.databricks._environment import admit
from batten.hosting.databricks._preparation import authors_notice
from batten.permissions import Approver, Ledger, PermissionsError, Policy
from test_databricks_capabilities import (
    OPS,
    Api,
    DurableStore,
    Provider,
    bindings,
    cohort,
    deploy,
)
from test_databricks_jobs_deployment import Log

__all__ = ["cohort"]

AUTHORS = ("user:dana@example.invalid",)


def folder(tmp_path: Path, name: str) -> Path:
    (tmp_path / name).mkdir()
    return tmp_path / name


async def request_for(deployment: Deployment, store: DurableStore) -> tuple[str, ...]:
    given, _ = bindings(Api(), store)
    with pytest.raises(PermissionsError, match="permission_pending"):
        await hosted_execution(deployment, given, NoCredentials(), Log(), Provider())
    (item,) = (await Ledger(store, Policy()).pending(OPS))[:1]
    return tuple(a for a in item.request.authors if a != item.request.requested_by)


async def test_the_authors_in_the_document_cannot_approve_the_release(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, authors=AUTHORS)
    assert deployment.authors == AUTHORS
    store = DurableStore()
    assert await request_for(deployment, store) == AUTHORS
    ledger = Ledger(store, Policy())
    (item,) = (await ledger.pending(OPS))[:1]
    with pytest.raises(PermissionsError, match="approval_self"):
        await ledger.decide(
            item.request.id,
            "approve",
            Approver(AUTHORS[0], frozenset({"operator"})),
            decision_id="d-author",
            expected_version=item.version,
        )


async def test_a_spaced_or_cased_author_is_the_same_one_in_the_ledger(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, authors=("user:Dana@Example.invalid",))
    store = DurableStore()
    assert await request_for(deployment, store) == ("user:Dana@Example.invalid",)
    ledger = Ledger(store, Policy())
    (item,) = (await ledger.pending(OPS))[:1]
    with pytest.raises(PermissionsError, match="approval_self"):
        await ledger.decide(
            item.request.id,
            "approve",
            Approver(AUTHORS[0], frozenset({"operator"})),
            decision_id="d-author",
            expected_version=item.version,
        )


async def test_no_authors_leaves_the_list_empty(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, authors=())
    assert deployment.authors == ()
    assert await request_for(deployment, DurableStore()) == ()


async def test_a_revision_recorded_without_authors_warns_once_at_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = DurableStore()
    await request_for(deploy(folder(tmp_path, "a"), authors=()), store)
    assert "do not apply" not in caplog.text
    await request_for(deploy(folder(tmp_path, "b"), authors=AUTHORS), store)
    assert caplog.text.count("do not apply to this revision") == 1
    assert "new release revision" in caplog.text
    assert AUTHORS[0] not in caplog.text


async def test_the_letter_case_of_the_recorded_authors_does_not_raise_the_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = DurableStore()
    await request_for(
        deploy(folder(tmp_path, "a"), authors=("user:DANA@example.invalid",)), store
    )
    await request_for(deploy(folder(tmp_path, "b"), authors=AUTHORS), store)
    assert "do not apply" not in caplog.text


MALFORMED = [
    ("dana@example.invalid", "must start with `user:`"),
    ("User:dana@example.invalid", "must start with `user:`"),
    ("user:dana @example.invalid", "white space"),
    ("user:", "names nobody"),
    ("service-principal:12345678", "must start with `user:`"),
]


@pytest.mark.parametrize(("entry", "why"), MALFORMED)
def test_a_malformed_author_is_refused(entry: str, why: str) -> None:
    with pytest.raises(ValueError, match=rf"{entry!r}.*{why}"):
        check_authors([AUTHORS[0], entry])


def test_authors_must_be_a_list_of_text_listed_once() -> None:
    assert check_authors([]) == ()
    assert check_authors(list(AUTHORS)) == AUTHORS
    with pytest.raises(ValueError, match="must be a list"):
        check_authors("user:dana@example.invalid")
    with pytest.raises(ValueError, match="is not text"):
        check_authors([7])
    with pytest.raises(ValueError, match="listed twice"):
        check_authors(["user:dana@example.invalid", "user:DANA@example.invalid"])


def test_a_malformed_author_stops_preparation(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must start with `user:`"):
        deploy(tmp_path, authors=("dana@example.invalid",))


def test_preparation_says_which_authors_it_wrote() -> None:
    assert authors_notice(AUTHORS) == f"authors: {AUTHORS[0]}"
    assert "no authors, control off" in authors_notice(())


@pytest.mark.parametrize(
    "extra", [[], ["--authors", AUTHORS[0], "--no-authors"]], ids=["neither", "both"]
)
def test_the_command_needs_authors_or_the_explicit_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: list[str]
) -> None:
    line = ["prepare", "b.bab", str(tmp_path), "i.json", "resource", *extra]
    monkeypatch.setattr(sys, "argv", line)
    with pytest.raises(SystemExit) as stopped:
        prepare_databricks_app.main()
    assert stopped.value.code == 2


def test_the_removed_variable_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = deploy(tmp_path, authors=AUTHORS)
    monkeypatch.setenv("BATTEN_MANIFEST_AUTHORS", AUTHORS[0])
    with pytest.raises(ValueError, match="no longer read"):
        admit(tmp_path / "app.bab", tmp_path)
    assert deployment.authors == AUTHORS
