"""`batten.identity/1` conformance: the same promise asserted of every provider.

Each provider is built by a factory that yields a `Subject`: an actor who holds `read` but not
`write`, a way to forge and to revoke, and the provider. Databricks is built from a fabricated
deployment, with no workspace."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from zipfile import ZipFile

import pytest
from batten.asgi import LocalIdentities
from batten.contracts import Actor, Identity
from batten.hosting.databricks import _deployment, _preparation
from batten.hosting.databricks._deployment import Deployment, load, pin
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks._preparation import prepare
from batten.hosting.databricks.identity import DatabricksIdentities


@dataclass
class Subject:
    provider: Identity
    person: Actor
    revoke: Callable[[], None]


def local(_: Path) -> Subject:
    people = {"sam": {"operations": ["read"], "profile": {"name": "Sam"}}}
    identities = LocalIdentities(people, max_sessions=4, ttl_seconds=60)
    cookie = identities.login("sam")
    person = identities.resolve(cookie)
    assert person is not None
    return Subject(identities, person, lambda: identities.revoke("sam"))


def release(tmp_path: Path) -> Deployment:
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [
            {
                "extensions": {
                    "umf.actions": {
                        "actions": [
                            {
                                "id": op,
                                "authorization": {
                                    "kind": "roles",
                                    "profile": "p",
                                    "roles": [role],
                                },
                            }
                            for op, role in (("read", "member"), ("write", "admin"))
                        ]
                    }
                }
            }
        ],
        "extensions": {"umf.app": {"roles": [{"id": "member"}, {"id": "admin"}]}},
    }).encode()
    prepared = json.dumps({
        "format": "umf.app.local-postgres/1",
        "sourceSha256": pin("example.app", source)["sha256"],
        "operations": ["read", "write"],
    }).encode()
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {**pin("example.app", source), "path": "application.umf.json"},
        "prepared": {
            "prepared.json": pin("prepared.json", prepared)["sha256"],
            "worker.mjs": pin("worker.mjs", b"w")["sha256"],
        },
    })
    archive = tmp_path / "app.bab"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", manifest)
        bundle.writestr("application.umf.json", source)
        bundle.writestr("prepared.json", prepared)
        bundle.writestr("worker.mjs", b"w")
    for name in ("worker.mjs", "app.js", "app.css"):
        (tmp_path / name).write_bytes(f"hosted {name}".encode())
    user = "user:person@example.org"
    (tmp_path / "identities.json").write_text(
        json.dumps({
            "identityBindings": [
                {"principal": user, "subject": "123@456", "key": "business-key"}
            ],
            "roles": [
                {"role": "member", "principals": [user]},
                {"role": "admin", "principals": []},
            ],
        })
    )
    approval = prepare(
        archive,
        tmp_path,
        tmp_path / "identities.json",
        "postgres:e/a",
        source=tmp_path,
        authors=("user:author@example.invalid",),
    )
    return load(tmp_path, archive, approval)


def databricks(tmp_path: Path) -> Subject:
    deployment = release(tmp_path)
    identities = DatabricksIdentities(deployment, platform=APPS_PLATFORM)
    person = Actor("user:person@example.org", session="123@456")

    def revoke() -> None:
        identities.people.pop("user:person@example.org")

    return Subject(identities, person, revoke)


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)
    # This conformance fixture exercises identity against a synthetic deployment.
    monkeypatch.setattr(
        _preparation,
        "compile_install_statements",
        lambda _command: ["SELECT 1"],
    )


@pytest.fixture(params=[local, databricks], ids=["local", "databricks"])
def subject(request: pytest.FixtureRequest, tmp_path: Path) -> Subject:
    return request.param(tmp_path)


async def test_a_granted_operation_is_allowed(subject: Subject) -> None:
    assert await subject.provider.check(subject.person, "read") is True


async def test_an_operation_outside_the_grant_is_refused(subject: Subject) -> None:
    assert await subject.provider.check(subject.person, "write") is False
    assert await subject.provider.check(subject.person, "nonexistent") is False


async def test_an_unknown_actor_is_refused(subject: Subject) -> None:
    stranger = Actor("user:stranger@example.org", session="1@1")
    assert await subject.provider.check(stranger, "read") is False


async def test_a_forged_or_missing_session_is_refused(subject: Subject) -> None:
    for session in ("forged", "", None):
        forged = replace(subject.person, session=session)
        assert await subject.provider.check(forged, "read") is False


async def test_a_person_subject_is_not_admitted_under_another_kind(
    subject: Subject,
) -> None:
    service = replace(subject.person, kind="service")
    assert await subject.provider.check(service, "read") is False


async def test_a_revoked_person_is_refused(subject: Subject) -> None:
    assert await subject.provider.check(subject.person, "read") is True
    subject.revoke()
    assert await subject.provider.check(subject.person, "read") is False


async def test_check_answers_a_bool_for_any_text(subject: Subject) -> None:
    for text in ("", " ", "a" * 10_000, "\x00", "😀", "read\n", "../read"):
        assert await subject.provider.check(subject.person, text) is False
        odd = Actor(text, session=text)
        assert await subject.provider.check(odd, text) is False
