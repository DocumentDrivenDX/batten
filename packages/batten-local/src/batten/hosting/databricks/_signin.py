from __future__ import annotations

import json
from pathlib import Path

from ._bundle import run_cli


def cli_token(profile: str) -> str:
    out = run_cli(
        ["databricks", "auth", "token", "--profile", profile, "--output", "json"],
        Path.cwd(),
    )
    return str(json.loads(out)["access_token"])
