from __future__ import annotations

import asyncio
import re
import sys
import threading
from datetime import UTC, datetime
from importlib.metadata import version
from urllib.parse import urlsplit

from batten.hosting.local.artifacts import ArgumentParser

from ._signin import Signin, cli_app, cli_signin

CLI_SECONDS = 30
EARLY_SECONDS = 60
HOST = re.compile(
    r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
)


def origin_of(url: str) -> str:
    """The `https` origin of an App's `url`: a host and an optional port from 1 to 65535,
    with no userinfo, path, query or fragment."""
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        raise ValueError("the App's url has a bad port") from None
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or not HOST.fullmatch(host)
        or "@" in parts.netloc
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or port == 0
    ):
        raise ValueError("the App's url is not a plain https origin")
    return f"https://{host}" + (f":{port}" if port else "")


class Token:
    """The person's workspace token, in memory only, fetched again through the CLI."""

    def __init__(self, profile: str, origin: str) -> None:
        self._profile, self._origin = profile, origin
        self._lock = threading.Lock()
        self._signin: Signin | None = None

    def refresh(self) -> None:
        with self._lock:
            self._fetch()

    def _fetch(self) -> None:
        try:
            self._signin = cli_signin(self._profile, CLI_SECONDS)
        except OSError as error:
            print(f"bridge: {error}", file=sys.stderr)

    def headers(self) -> dict[str, str]:
        with self._lock:
            held = self._signin
            if held is None or (
                held.expiry is not None
                and (held.expiry - datetime.now(UTC)).total_seconds() < EARLY_SECONDS
            ):
                self._fetch()
            if self._signin is None:
                raise OSError("no sign-in")
            return {
                "Authorization": f"Bearer {self._signin.token}",
                "Origin": self._origin,
                "User-Agent": f"batten-mcp-bridge/{version('novirhyza-batten')}",
            }


def mcp_bridge_command(argv: list[str]) -> int:
    parser = ArgumentParser(prog="batten-databricks mcp-bridge")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--app", required=True)
    args = parser.parse_args(argv)
    try:
        from batten.mcp import relay_stdio
    except ImportError:
        print(
            "MCP needs the mcp extra: pip install 'novirhyza-batten-local[mcp]'",
            file=sys.stderr,
        )
        return 2
    try:
        found = cli_app(args.profile, args.app, CLI_SECONDS)
        origin = origin_of(found.url)
        token = Token(args.profile, origin)
        cli_signin(args.profile, CLI_SECONDS)
    except (OSError, ValueError) as error:
        print(
            f"mcp-bridge refused: {error}; sign in with: databricks auth login --profile {args.profile}",
            file=sys.stderr,
        )
        return 2
    print(f"mcp-bridge: App {args.app}, created by {found.creator}", file=sys.stderr)
    needed = f"sign-in needed: databricks auth login --profile {args.profile} (App {args.app})"
    asyncio.run(
        relay_stdio(origin + "/mcp", token.headers, token.refresh, signin_needed=needed)
    )
    return 0
