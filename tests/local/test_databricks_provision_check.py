import sys
from collections.abc import Generator
from contextlib import contextmanager
from types import SimpleNamespace

import batten.hosting.databricks.__main__ as entry
import batten.hosting.databricks._data_commands as data_commands
import pytest
from batten.umf_postgres.hosted import HostedConnection
from installation_double import marked

DSN = "host=db.test sslmode=verify-full"


class Provider:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def check(self, admin: object, role: str) -> dict[str, str]:
        self.calls.append("check")
        return {}

    def link_outbox(self, dsn: str) -> None:
        self.calls.append("link_outbox")


def run(monkeypatch: pytest.MonkeyPatch, *flags: str) -> list[str]:
    calls: list[str] = []
    admitted = SimpleNamespace(
        stores=object(), data=SimpleNamespace(tables=False, pin=None)
    )

    @contextmanager
    def fake_stage(
        admitted: object, deployment: str
    ) -> Generator[tuple[Provider, None]]:
        yield Provider(calls), None

    monkeypatch.setattr(entry, "admit", lambda bundle, deployment: None)
    monkeypatch.setattr(entry, "admit_operator", lambda bundle, deployment: admitted)
    monkeypatch.setattr(data_commands, "stage", fake_stage)
    marked(monkeypatch, data_commands)
    monkeypatch.setattr(
        data_commands, "provisioning_connection", lambda _binding: HostedConnection(DSN)
    )
    monkeypatch.setattr(
        sys, "argv", ["x", "bundle", "deployment", "--provision", "app_runtime", *flags]
    )
    entry.main()
    return calls


def test_a_check_reports_and_links_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(monkeypatch, "--check") == ["check"]
