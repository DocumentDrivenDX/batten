from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.hosting.databricks import _audit_cli as cli
from batten.hosting.databricks._deployment import Deployment

ARGV = ["app.bab", "deployment", "--as", "user:ana@example.com"]


def admitted(components: tuple[str, ...]) -> Deployment:
    return cast(
        Deployment,
        SimpleNamespace(
            stores=SimpleNamespace(schema="batten_store", components=components),
            artifact=SimpleNamespace(id="desk"),
        ),
    )


def run(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    components: tuple[str, ...] = ("audit",),
) -> tuple[int, list[tuple[Any, ...]]]:
    calls: list[tuple[Any, ...]] = []

    @contextmanager
    def connect() -> Generator[str]:
        yield "db"

    def session(*_: object) -> object:
        return SimpleNamespace(
            admitted=admitted(components), connection=SimpleNamespace(connect=connect)
        )

    def remove(*call: Any) -> dict[str, object]:
        calls.append(call)
        return {"removed": 2}

    monkeypatch.setattr(cli, "operator_session", session)
    monkeypatch.setattr(cli, "remove_older", remove)

    def unused(bundle: Path, folder: Path) -> Deployment:
        return admitted(components)

    return cli.audit_retention_command(argv, unused), calls


def test_it_names_the_application_the_period_and_the_operator(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, calls = run(monkeypatch, [*ARGV, "--older-than-days", "2600"])
    assert code == 0
    assert calls == [("db", "batten_store", "desk", 2600, "user:ana@example.com")]
    assert json.loads(capsys.readouterr().out) == {"removed": 2}


@pytest.mark.parametrize(
    "argv",
    [
        ["app.bab", "deployment", "--as", "ana", "--older-than-days", "9"],
        [*ARGV, "--older-than-days", "0"],
        [*ARGV, "--older-than-days", "-5"],
    ],
)
def test_a_bad_operator_or_period_deletes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    code, calls = run(monkeypatch, argv)
    assert (code, calls) == (2, [])
    assert "audit-retention refused" in capsys.readouterr().err


def test_a_binding_without_audit_is_a_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, calls = run(monkeypatch, [*ARGV, "--older-than-days", "9"], ("jobs",))
    assert (code, calls) == (2, [])
    assert "does not list audit" in capsys.readouterr().err
