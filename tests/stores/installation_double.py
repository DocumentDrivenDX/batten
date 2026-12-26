from __future__ import annotations

from types import ModuleType

import pytest
from batten.hosting.databricks import _installation


def marked(monkeypatch: pytest.MonkeyPatch, *importers: ModuleType) -> list[object]:
    seen: list[object] = []
    monkeypatch.setattr(_installation, "check_installation", seen.append)
    for module in (_installation, *importers):
        if hasattr(module, "record_release"):
            monkeypatch.setattr(module, "record_release", lambda *_: None)
    return seen
