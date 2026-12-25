from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import NoReturn

import pytest
from batten.capabilities import permission_drafts
from batten.hosting.databricks import _job_command
from batten.hosting.databricks._browser import bound_hosts
from batten.hosting.databricks._capabilities import (
    REQUESTED_BY,
    DatabricksBindings,
    NoCredentials,
    effective_bindings,
)
from batten.hosting.databricks._composition import hosted_execution
from batten.hosting.databricks._deployment import Deployment
from batten.hosting.databricks._environment import authors_from_environment
from batten.hosting.databricks._job import JobRequest
from batten.hosting.databricks._job_command import execute_job
from batten.hosting.databricks._serving import Limits, Serving
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.permissions import Approver, Ledger, PermissionsError, Policy, Store
from test_databricks_capabilities import (
    OPS,
    Api,
    DurableStore,
    Provider,
    bindings,
    cohort,
    deploy,
)
from test_databricks_jobs_deployment import JOBS, Log

__all__ = ["cohort"]

AUTHORS = ("user:dana@example.invalid",)


async def authors_on_the_request(
    deployment: Deployment, given: DatabricksBindings, environment: tuple[str, ...]
) -> tuple[str, ...]:
    chosen = effective_bindings(deployment, given, environment)
    assert chosen is not None
    with pytest.raises(PermissionsError, match="permission_pending"):
        await hosted_execution(deployment, chosen, NoCredentials(), Log(), Provider())
    assert chosen.ledger is not None
    (item,) = (await Ledger(chosen.ledger, Policy()).pending(OPS))[:1]
    return tuple(a for a in item.request.authors if a != item.request.requested_by)


async def test_an_author_from_the_environment_cannot_approve_the_release(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    store = DurableStore()
    given, _ = bindings(Api(), store)
    assert given.authors == ()
    assert await authors_on_the_request(deployment, given, AUTHORS) == AUTHORS
    ledger = Ledger(store, Policy())
    (item,) = (await ledger.pending(OPS))[:1]
    author = Approver(AUTHORS[0], frozenset({"operator"}))
    with pytest.raises(PermissionsError, match="approval_self"):
        await ledger.decide(
            item.request.id,
            "approve",
            author,
            decision_id="d-author",
            expected_version=item.version,
        )


async def test_authors_set_in_code_and_the_environment_when_equal(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    both = replace(given, authors=AUTHORS)
    assert effective_bindings(deployment, both, AUTHORS) is both
    assert await authors_on_the_request(deployment, both, AUTHORS) == AUTHORS


def test_authors_in_code_and_in_the_environment_that_differ_are_refused(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    with pytest.raises(ValueError, match="BATTEN_MANIFEST_AUTHORS"):
        effective_bindings(
            deployment, replace(given, authors=("user:ben@example.invalid",)), AUTHORS
        )


def test_without_authors_anywhere_the_list_stays_empty(tmp_path: Path) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    assert effective_bindings(deployment, given, ()) is given
    kept = effective_bindings(deployment, replace(given, authors=AUTHORS), ())
    assert kept is not None and kept.authors == AUTHORS


def test_the_app_host_takes_the_environments_authors_for_its_own_bindings(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    serving = Serving(
        deployment,
        "dsn",
        tmp_path / "audit",
        DatabricksIdentities(deployment),
        given,
        None,
        AUTHORS,
        Limits(),
    )
    assert serving.bindings is not None and serving.bindings.authors == AUTHORS


async def test_a_job_takes_the_environments_authors_for_its_own_bindings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = deploy(tmp_path, jobs=JOBS)
    given, _ = bindings(Api())
    seen: list[DatabricksBindings | None] = []

    def stop(
        _deployment: object,
        _hosted: object,
        chosen: DatabricksBindings | None,
        *_: object,
    ) -> NoReturn:
        seen.append(chosen)
        raise RuntimeError("stopped")

    monkeypatch.setattr(_job_command, "_staged", stop)
    with pytest.raises(RuntimeError, match="stopped"):
        await execute_job(
            deployment,
            "postgresql://batten@localhost/none",
            tmp_path / "audit",
            JobRequest("submit", {}, "r"),
            given,
            authors=AUTHORS,
        )
    assert seen[0] is not None and seen[0].authors == AUTHORS


def test_the_same_authors_in_another_order_or_with_space_are_equal(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    both = replace(given, authors=("user:b@x.invalid", "user:a@x.invalid") * 2)
    assert (
        effective_bindings(deployment, both, (" user:a@x.invalid", "user:b@x.invalid "))
        is both
    )


def test_a_difference_in_letter_case_is_the_same_author(tmp_path: Path) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    both = replace(given, authors=("user:dana@example.invalid",))
    assert effective_bindings(deployment, both, ("user:Dana@Example.invalid",)) is both
    shouted = ("user:DANA@example.invalid",)
    assert effective_bindings(deployment, both, shouted) is both


def test_authors_that_differ_by_more_than_case_show_both_lists(tmp_path: Path) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    with pytest.raises(
        ValueError, match=r"\(user:Dana@x.invalid\).*\(user:ben@x.invalid\)"
    ):
        effective_bindings(
            deployment,
            replace(given, authors=("user:ben@x.invalid",)),
            ("user:Dana@x.invalid",),
        )


MALFORMED = [
    ("dana@example.invalid", "must start with `user:`"),
    ("User:dana@example.invalid", "must start with `user:`"),
    ("user:dana @example.invalid", "white space"),
    ("user:", "names nobody"),
    ("service-principal:12345678", "must start with `user:`"),
]


@pytest.mark.parametrize(("entry", "why"), MALFORMED)
def test_a_malformed_author_refuses_the_start_from_either_source(
    tmp_path: Path, entry: str, why: str
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    with pytest.raises(ValueError, match=rf"BATTEN_MANIFEST_AUTHORS.*{entry!r}.*{why}"):
        effective_bindings(deployment, given, (AUTHORS[0], entry))
    with pytest.raises(ValueError, match=rf"bindings.*{entry!r}.*{why}"):
        effective_bindings(deployment, replace(given, authors=(entry,)), ())


def test_empty_entries_are_dropped_from_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BATTEN_MANIFEST_AUTHORS", f"{AUTHORS[0]},,user:b@x.invalid, ,")
    assert authors_from_environment() == (AUTHORS[0], "user:b@x.invalid")
    monkeypatch.setenv("BATTEN_MANIFEST_AUTHORS", "  ")
    assert authors_from_environment() == ()
    monkeypatch.delenv("BATTEN_MANIFEST_AUTHORS")
    assert authors_from_environment() == ()


async def test_a_blank_or_trailing_entry_does_not_stop_the_start(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api())
    blank = replace(given, authors=("  ", AUTHORS[0], ""))
    assert await authors_on_the_request(deployment, blank, (" ", "")) == AUTHORS
    only_blank = replace(given, authors=(" ",))
    chosen = effective_bindings(deployment, only_blank, AUTHORS)
    assert chosen is not None and chosen.authors == AUTHORS
    assert effective_bindings(deployment, given, ("", " ")) is given


async def test_the_letter_case_of_the_recorded_authors_does_not_raise_the_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api(), DurableStore())
    await authors_on_the_request(deployment, given, ("user:DANA@example.invalid",))
    await authors_on_the_request(deployment, given, AUTHORS)
    assert "do not apply" not in caplog.text


def test_the_bindings_constructor_still_passes_a_bare_form_through() -> None:
    assert DatabricksBindings(authors=("ops",)).authors == ("ops",)


async def test_a_revision_recorded_without_authors_warns_at_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    deployment = deploy(tmp_path)
    store = DurableStore()
    given, _ = bindings(Api(), store)
    await authors_on_the_request(deployment, given, ())
    assert "do not apply" not in caplog.text
    await authors_on_the_request(deployment, given, AUTHORS)
    assert caplog.text.count("do not apply to this revision") == 1
    assert "new release revision" in caplog.text
    assert AUTHORS[0] not in caplog.text


async def refuse_as_approver(deployment: Deployment, store: Store, author: str) -> None:
    ledger = Ledger(store, Policy())
    (item,) = (await ledger.pending(OPS))[:1]
    with pytest.raises(PermissionsError, match="approval_self"):
        await ledger.decide(
            item.request.id,
            "approve",
            Approver(author, frozenset({"operator"})),
            decision_id="d-author",
            expected_version=item.version,
        )


async def test_a_spaced_author_in_bindings_and_environment_is_recorded_stripped(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    store = DurableStore()
    given, _ = bindings(Api(), store)
    spaced = replace(given, authors=(f" {AUTHORS[0]} ",))
    assert await authors_on_the_request(deployment, spaced, AUTHORS) == AUTHORS
    await refuse_as_approver(deployment, store, AUTHORS[0])


async def test_a_spaced_author_in_bindings_alone_is_recorded_stripped(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path)
    store = DurableStore()
    given, _ = bindings(Api(), store)
    spaced = replace(given, authors=(f" {AUTHORS[0]} ",))
    assert await authors_on_the_request(deployment, spaced, ()) == AUTHORS
    await refuse_as_approver(deployment, store, AUTHORS[0])


async def test_a_revision_recorded_with_a_spaced_author_warns_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    deployment = deploy(tmp_path)
    given, _ = bindings(Api(), DurableStore())
    stored = replace(given, authors=(f" {AUTHORS[0]} ",))
    chosen = effective_bindings(deployment, stored, ())
    assert chosen is not None and chosen.ledger is not None
    ledger = Ledger(chosen.ledger, Policy())
    await ledger.submit(
        deployment.artifact.id,
        deployment.artifact.digest,
        hashlib.sha256(deployment.artifact.digest.encode()).hexdigest(),
        permission_drafts(deployment.settings, bound_hosts(None)),
        requested_by=REQUESTED_BY,
        authors=stored.authors,
    )
    await authors_on_the_request(deployment, given, AUTHORS)
    assert caplog.text.count("do not apply to this revision") == 1
