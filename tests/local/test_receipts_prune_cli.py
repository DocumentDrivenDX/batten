from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from batten.hosting.databricks import _receipts_cli as cli
from batten.hosting.databricks._deployment import Deployment
from batten.hosting.databricks._relational import DataBinding
from installation_double import marked


def admitted(bundle: Path, folder: Path) -> Deployment:
    return cast(Deployment, SimpleNamespace(data=DataBinding()))


DSN = "host=db.example.com dbname=app user=owner sslmode=verify-full"


class Provider:
    def __init__(self, outcome: object) -> None:
        self.outcome, self.dsn = outcome, ""

    async def prune(self, dsn: str) -> int:
        self.dsn = dsn
        if isinstance(self.outcome, Exception):
            raise self.outcome
        assert isinstance(self.outcome, int)
        return self.outcome


def run(
    monkeypatch: pytest.MonkeyPatch,
    provider: Provider,
    admit: Callable[[Path, Path], Deployment] = admitted,
) -> int:
    @contextmanager
    def fake(deployment: object, dsn: str) -> Generator[tuple[Provider, Path]]:
        yield provider, Path()

    monkeypatch.setattr(cli, "stage", fake)
    marked(monkeypatch)
    monkeypatch.setenv("BATTEN_PROVISION_DATABASE_URL", DSN)
    return cli.receipts_prune_command(["app.bab", "deployment"], admit)


def test_it_prunes_with_the_owner_login_and_prints_the_count(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = Provider(3)
    assert run(monkeypatch, provider) == 0
    assert capsys.readouterr().out.strip() == "3"
    assert provider.dsn == DSN


@pytest.mark.parametrize(
    "failure",
    [ValueError("prune refused: OperationalError"), OSError("no route")],
)
def test_a_database_failure_is_a_refusal_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
) -> None:
    assert run(monkeypatch, Provider(failure)) == 2
    assert "refused" in capsys.readouterr().err


def test_a_missing_login_or_an_unadmitted_release_is_a_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def deny(bundle: Path, folder: Path) -> Deployment:
        raise ValueError("pins differ")

    assert run(monkeypatch, Provider(0), deny) == 2
    monkeypatch.delenv("BATTEN_PROVISION_DATABASE_URL")
    assert cli.receipts_prune_command(["app.bab", "deployment"], admitted) == 2
