"""`batten run --mcp-catalog` refuses what it does not serve, before any PostgreSQL work."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from test_app_bundle import bundle


def test_a_catalog_is_refused_beside_a_single_operation_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from batten.hosting.local import _cli

    path = tmp_path / "t.bab"
    bundle(path)
    catalog = tmp_path / "catalog.json"
    catalog.write_text("{}")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "batten",
            "run",
            str(path),
            "--operation",
            "x",
            "--mcp-catalog",
            str(catalog),
        ],
    )
    with pytest.raises(SystemExit) as refused:
        _cli.main()
    assert refused.value.code == 1
    assert "takes no" in capsys.readouterr().err
