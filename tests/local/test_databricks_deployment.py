from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from batten.hosting.databricks import _deployment, _preparation
from batten.hosting.databricks._deployment import load, pin
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks._preparation import prepare
from batten.hosting.databricks.identity import DatabricksIdentities
from starlette.requests import Request

POLICY = {"kind": "policy", "profile": "p", "resources": []}


@pytest.fixture
def release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)
    monkeypatch.setattr(
        _preparation,
        "compile_install_statements",
        lambda _command: ["SELECT 1"],
    )
    directory = tmp_path
    source = json.dumps({
        "id": "example.app",
        "umf": "0.10.0",
        "modules": [
            {
                "extensions": {
                    "umf.actions": {
                        "actions": [{"id": "submit", "authorization": POLICY}]
                    }
                }
            }
        ],
        "extensions": {"umf.app": {"roles": [{"id": "member"}]}},
    }).encode()
    prepared = json.dumps({
        "format": "umf.app.local-postgres/1",
        "sourceSha256": pin("example.app", source)["sha256"],
        "operations": ["submit"],
    }).encode()
    archived_worker = b"original worker"
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {**pin("example.app", source), "path": "application.umf.json"},
        "prepared": {
            name: pin(name, data)["sha256"]
            for name, data in {
                "prepared.json": prepared,
                "worker.mjs": archived_worker,
            }.items()
        },
    })
    archive = directory / "app.bab"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", manifest)
        bundle.writestr("application.umf.json", source)
        bundle.writestr("prepared.json", prepared)
        bundle.writestr("worker.mjs", archived_worker)
    for name in ("worker.mjs", "app.js", "app.css"):
        (directory / name).write_bytes(f"hosted {name}".encode())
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


def test_deployment_uses_separate_worker_and_rejects_bad_pins(
    tmp_path: Path, release: tuple[Path, str]
) -> None:
    archive, approval = release
    original = archive.read_bytes()
    deployment = load(tmp_path, archive, approval)
    assert deployment.worker == b"hosted worker.mjs"
    assert deployment.operation_names == ("submit",)
    assert deployment.ddl == ("SELECT 1",)
    assert archive.read_bytes() == original
    with pytest.raises(ValueError, match="environment approval digest differs"):
        load(tmp_path, archive, "wrong")
    (tmp_path / "postgres-install.json").write_bytes(b"changed install plan")
    with pytest.raises(ValueError, match="release or hosted artifact pins differ"):
        load(tmp_path, archive, approval)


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
