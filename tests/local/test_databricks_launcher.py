"""An App's own launcher hands the host the engine its operator installed."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest
from batten.hosting.databricks import __main__ as command
from batten.hosting.databricks.embedded import DatabricksBindings

FROM_ENVIRONMENT = (
    "origin_from_environment",
    "audit_from_environment",
    "verifier_from_environment",
    "key_from_environment",
    "token_seconds_from_environment",
    "material_from_environment",
    "identity_key_from_environment",
)


def test_the_launcher_passes_its_bindings_to_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[Any] = []

    def create(*args: Any, **_: Any) -> SimpleNamespace:
        given.append(args[4])
        return SimpleNamespace(state=SimpleNamespace(drain=None))

    for name in FROM_ENVIRONMENT:
        monkeypatch.setattr(command, name, lambda *_: None)
    monkeypatch.setattr(
        command, "admit", lambda *_: SimpleNamespace(stores=None, data=None)
    )
    monkeypatch.setattr(command, "connection_for", lambda *_, **__: None)
    monkeypatch.setattr(command, "create_app", create)
    monkeypatch.setattr(command, "serve", lambda *_: None)
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8000")
    monkeypatch.setattr(sys, "argv", ["run.py", "app.bab", "deployment"])
    bindings = DatabricksBindings()

    command.main(bindings)

    assert given == [bindings]
    assert given[0] is bindings
