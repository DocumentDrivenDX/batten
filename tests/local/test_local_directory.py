"""The identity directory on the local host (CONTRACT-036)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from approval_desk.cli import application
from batten.directory import DirectoryError
from batten.hosting.local import LocalRuntime, LocalSettings

DESK = Path(__file__).resolve().parents[2] / "examples/approval-desk"


def test_an_application_that_declares_a_directory_does_not_start(
    tmp_path: Path,
) -> None:
    desk = replace(
        application(DESK / "model/approval.umf.json", DESK / "web"),
        capability_settings={"directory": {"read": ["self"]}},
    )
    settings = LocalSettings(tmp_path, 8832, 4, 60.0, 65536, 16, 600.0)
    with pytest.raises(DirectoryError, match="capability_unavailable"):
        LocalRuntime(desk, settings)
