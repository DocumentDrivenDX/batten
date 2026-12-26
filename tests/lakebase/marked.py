from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from batten.hosting.databricks import _data_commands
from batten.hosting.databricks._installation import (
    Mode,
    Session,
    check_installation,
    record_release,
)
from batten.umf_postgres.hosted import HostedConnection


def documents(**given: Any) -> Any:
    found: dict[str, Any] = {
        "resource": "postgres:fabricated",
        "artifact": SimpleNamespace(id="example.app", digest="r1"),
        "environment_sha256": "e" * 64,
        "stores": None,
    }
    return SimpleNamespace(**{**found, **given})


def reach(monkeypatch: pytest.MonkeyPatch, dsn: str) -> None:
    monkeypatch.setattr(
        _data_commands, "provisioning_connection", lambda *_: HostedConnection(dsn)
    )


def mark(dsn: str, admitted: Any) -> None:
    session = Session(admitted, HostedConnection(dsn), Mode.INSTALL)
    check_installation(session)
    record_release(session)
