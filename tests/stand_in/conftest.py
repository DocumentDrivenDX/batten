from __future__ import annotations

from collections.abc import Iterator

import pytest
from wire import AMBIENT, Wire


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Iterator[Wire]:
    import requests.adapters

    for name in AMBIENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", "/nonexistent")
    wire = Wire()
    monkeypatch.setattr(
        requests.adapters.HTTPAdapter,
        "send",
        lambda adapter, request, **kw: wire.send(adapter, request, **kw),
    )
    yield wire
