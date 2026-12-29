from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ._bundle import run_cli

DEFAULT_TIMEOUT = 900


@dataclass(frozen=True)
class Signin:
    token: str
    expiry: datetime | None


@dataclass(frozen=True)
class AppInfo:
    url: str
    creator: str


def _profile_only() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("DATABRICKS_")}


def _cli(words: list[str], timeout: float) -> object:
    command = f"databricks {' '.join(words[:2])}"
    try:
        out = run_cli(
            ["databricks", *words, "--output", "json"],
            Path.cwd(),
            env=_profile_only(),
            timeout=timeout,
        )
        return json.loads(out)
    except OSError as error:
        raise OSError(f"{command} failed: {error}") from None
    except ValueError:
        raise OSError(f"{command} printed no JSON") from None


def _expiry(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def cli_signin(profile: str, timeout: float = DEFAULT_TIMEOUT) -> Signin:
    body = _cli(["auth", "token", "--profile", profile], timeout)
    if not isinstance(body, dict) or not isinstance(body.get("access_token"), str):
        raise OSError("databricks auth token printed no access_token")
    return Signin(body["access_token"], _expiry(body.get("expiry")))


def cli_token(profile: str) -> str:
    return cli_signin(profile).token


def cli_app(profile: str, name: str, timeout: float = DEFAULT_TIMEOUT) -> AppInfo:
    body = _cli(["apps", "get", name, "--profile", profile], timeout)
    if not isinstance(body, dict) or not isinstance(body.get("url"), str):
        raise OSError("databricks apps get printed no url")
    creator = body.get("creator")
    return AppInfo(body["url"], creator if isinstance(creator, str) else "unknown")
