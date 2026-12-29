"""SD-046 slice 1a: the sign-in helper that `platform` and `mcp-bridge` share reads the CLI's
token with its expiry, runs the CLI with the profile as its only source, and names a failed
command without the token. The `databricks` shim stands in for the CLI."""

from __future__ import annotations

import asyncio
import json
import ssl
import urllib.request
from pathlib import Path

import pytest
from batten.hosting.databricks import _platform_cli, _signin
from batten.hosting.databricks._mcp_bridge import origin_of
from batten.hosting.databricks._platform_cli import rest_over_cli
from batten.testing import FakeWorkspace

PRINCIPAL = "person-app-id"


async def test_the_platform_token_call_gets_the_cleaned_environment_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeWorkspace(principal=PRINCIPAL) as workspace:
        env = workspace.env(shim=tmp_path / "bin")
        monkeypatch.setenv("PATH", env["PATH"])
        monkeypatch.setenv("DATABRICKS_TOKEN", "stray-token")
        context = ssl.create_default_context(cafile=str(workspace.ca_file))
        monkeypatch.setattr(
            _platform_cli,
            "_OPENER",
            urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=context),
                _platform_cli._NoRedirect,
            ),
        )
        call = rest_over_cli(workspace.url, "P")
        found = await asyncio.to_thread(
            call, "GET", "/api/2.0/preview/scim/v2/Me", None
        )
        assert found["userName"] == PRINCIPAL
    entry = json.loads(
        (tmp_path / "bin" / "databricks.record").read_text().splitlines()[0]
    )
    assert entry["argv"][:2] == ["auth", "token"]
    assert not [k for k in entry["environ"] if k.startswith("DATABRICKS_")]


def test_the_signin_carries_the_expiry_and_a_failure_names_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeWorkspace(principal=PRINCIPAL) as workspace:
        env = workspace.env(shim=tmp_path / "bin")
        monkeypatch.setenv("PATH", env["PATH"])
        found = _signin.cli_signin("P", 30)
        assert found.expiry is not None and found.expiry.tzinfo is not None
        with pytest.raises(OSError, match="databricks apps get failed") as raised:
            _signin.cli_app("P", "no-such-app", 30)
        assert found.token not in str(raised.value)
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(OSError):
        _signin.cli_signin("P", 30)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8443",
        "https://user@127.0.0.1:8443",
        "https://127.0.0.1:8443/path",
        "https://127.0.0.1:8443/?q=1",
        "https://127.0.0.1:8443/#f",
        "https://127.0.0.1:0",
        "https://127.0.0.1:65536",
        "https://",
        "https://bad host",
    ],
)
def test_an_origin_with_a_path_userinfo_or_a_bad_port_is_refused(url: str) -> None:
    with pytest.raises(ValueError):
        origin_of(url)


def test_an_origin_is_a_host_and_an_optional_port() -> None:
    assert origin_of("https://notes-1.example.test/") == "https://notes-1.example.test"
    assert origin_of("https://127.0.0.1:65535") == "https://127.0.0.1:65535"
