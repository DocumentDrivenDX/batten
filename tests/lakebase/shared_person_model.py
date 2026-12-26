from __future__ import annotations

import json
from pathlib import Path
from typing import Any

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/shared-notes"
PLATFORM = ("identityKeyReaders", "toleratedFunctions", "toleratedGrantees")
CONFIGURATION: dict[str, Any] = {
    key: value
    for key, value in json.loads(
        (EXAMPLE / "table-configuration.json").read_text()
    ).items()
    if key not in PLATFORM
}
MODULE = CONFIGURATION["module"]
SCHEMA = CONFIGURATION["schema"]
HOST_LOGIN = CONFIGURATION["identityHostLogin"]


def model() -> dict[str, Any]:
    return json.loads((EXAMPLE / "notes.umf.json").read_text())
