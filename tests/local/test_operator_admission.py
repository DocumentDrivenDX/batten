from __future__ import annotations

import sys
from pathlib import Path

import batten.hosting.databricks.__main__ as entry
import pytest

ME = ["--as", "user:ana@example.com"]
DOCUMENTS = ["app.bab", "deployment"]
COMMANDS = {
    "tables-prepare": [
        "tables-prepare",
        *DOCUMENTS,
        "--configuration=c",
        "--prepared-migration=m",
        "--binding=b",
    ],
    "tables-migrate": ["tables-migrate", *DOCUMENTS, "--login", "app"],
    "stores-migrate": ["stores-migrate", *DOCUMENTS, "--login", "app"],
    "job-definitions": [
        "job-definitions",
        *DOCUMENTS,
        "--task-template=t",
        "--bundle-path=p",
        "--deployment-path=d",
    ],
    "platform": [
        "platform",
        "plan",
        *DOCUMENTS,
        "--operator=o",
        "--sources=s",
        "--initiator=i",
        "--deployer=d",
    ],
    "receipts-prune": ["receipts-prune", *DOCUMENTS],
    "audit-retention": [
        "audit-retention",
        *DOCUMENTS,
        *ME,
        "--older-than-days=1",
    ],
    "person-release": ["person-release", *DOCUMENTS, "ana@example.com"],
    "--provision": [*DOCUMENTS, "--provision", "app_runtime"],
    "permissions list": ["permissions", "list", *DOCUMENTS],
    "permissions approve": ["permissions", "approve", *DOCUMENTS, "r1", *ME],
    "permissions revoke": [
        "permissions",
        "revoke",
        *DOCUMENTS,
        "g1",
        *ME,
        "--reason=x",
    ],
    "permissions prune": [
        "permissions",
        "prune",
        *DOCUMENTS,
        "--application=a",
        *ME,
        "--reason=x",
    ],
    "permissions check": [
        "permissions",
        "check",
        *DOCUMENTS,
        "--manifest=m",
        "--application=a",
    ],
    "permissions orphans": [
        "permissions",
        "orphans",
        *DOCUMENTS,
        "--live-applications=l",
    ],
    "permissions approve-release": [
        "permissions",
        "approve-release",
        *DOCUMENTS,
        *ME,
        "--expect=e",
    ],
}


@pytest.mark.parametrize("argv", COMMANDS.values(), ids=COMMANDS.keys())
def test_every_operator_command_is_admitted_through_the_operator_profile(
    argv: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    admitted: list[str] = []

    def named(profile: str):
        def admit(bundle: Path, deployment: Path) -> object:
            admitted.append(profile)
            raise ValueError("stopped here")

        return admit

    monkeypatch.setattr(entry, "admit", named("app"))
    monkeypatch.setattr(entry, "admit_operator", named("operator"))
    monkeypatch.setattr(sys, "argv", ["batten-databricks", *argv])
    with pytest.raises(SystemExit):
        entry.main()
    assert admitted == ["operator"]
