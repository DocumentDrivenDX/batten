from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from _release import release_archive
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks._preparation import prepare
from batten.hosting.databricks._relational import REMOVED, data_binding
from batten.hosting.databricks.identity import DatabricksIdentities
from starlette.requests import Request


@pytest.fixture
def release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)
    return prepared(release_archive(tmp_path))


def prepared(archive: Path) -> tuple[Path, str]:
    directory = archive.parent
    identities = directory / "identities.json"
    identities.write_text(
        json.dumps({
            "identityBindings": [
                {
                    "principal": "user:person@example.org",
                    "subject": "123@456",
                    "key": "business-key",
                }
            ],
            "roles": [{"role": "member", "principals": ["user:person@example.org"]}],
        })
    )
    return archive, prepare(
        archive,
        directory,
        identities,
        "postgres:example/app",
        source=directory,
        authors=("user:author@example.invalid",),
    )


def test_a_deployment_rejects_bad_pins(
    tmp_path: Path, release: tuple[Path, str]
) -> None:
    archive, approval = release
    original = archive.read_bytes()
    deployment = load(tmp_path, archive, approval)
    assert deployment.operation_names == ("submit",)
    assert archive.read_bytes() == original
    with pytest.raises(ValueError, match="environment approval digest differs"):
        load(tmp_path, archive, "wrong")
    (tmp_path / "app.js").write_bytes(b"changed page")
    with pytest.raises(ValueError, match="release or hosted artifact pins differ"):
        load(tmp_path, archive, approval)


def test_a_bundle_with_a_node_worker_is_neither_prepared_nor_loaded(
    tmp_path: Path, release: tuple[Path, str]
) -> None:
    archive, approval = release
    with ZipFile(archive, "a") as bundle:
        bundle.writestr("worker.mjs", b"// a program")
    with pytest.raises(ValueError, match="which Batten no longer runs"):
        load(tmp_path, archive, approval)
    with pytest.raises(ValueError, match="which Batten no longer runs"):
        prepared(archive)


@pytest.mark.parametrize("provider", REMOVED)
def test_a_binding_that_ran_a_node_worker_says_what_to_use(provider: str) -> None:
    with pytest.raises(ValueError, match="ran a Node worker.*umf_postgres.hosted"):
        data_binding(provider, {})


async def test_identity_requires_exact_forwarded_email_and_subject(
    tmp_path: Path, release: tuple[Path, str]
) -> None:
    archive, approval = release
    identity = DatabricksIdentities(
        load(tmp_path, archive, approval), platform=APPS_PLATFORM
    )
    email = (b"x-forwarded-email", b"person@example.org")
    subject = (b"x-forwarded-user", b"123@456")

    assert await identity.resolve(Request({"type": "http", "headers": [email]})) is None
    assert (
        await identity.resolve(
            Request({"type": "http", "headers": [email, subject, subject]})
        )
        is None
    )
    bad_subject = (b"x-forwarded-user", b"987@456")
    assert (
        await identity.resolve(
            Request({"type": "http", "headers": [email, bad_subject]})
        )
        is None
    )
    actor = await identity.resolve(
        Request({"type": "http", "headers": [email, subject]})
    )
    assert actor is not None and await identity.check(actor, "submit")
    assert identity.people[actor.subject]["roles"] == ["member"]
