from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from batten.hosting.databricks._permissions_cli import apply, expected_keys, parser
from batten.permissions import Approver, Ledger, Listed, PermissionsError, Request

REQUEST = "a1" * 32
GRANT = f"grant-{REQUEST[:16]}"


class Grants:
    def __init__(self) -> None:
        self.revoked: list[str] = []

    async def listing(self, application: str | None = None) -> list[Listed]:
        request = Request(
            REQUEST,
            "desk",
            "r1",
            "c" * 64,
            "k",
            {},
            "d" * 64,
            True,
            "external",
            "host",
            "2026-01-01T00:00:00Z",
        )
        return [
            Listed(request, "approved", 2, GRANT, None, ("timeout_ms",)),
            Listed(replace(request, id="b2" * 32), "approved", 2, "grant-b2"),
            Listed(
                replace(request, id="c3" * 32),
                "revoked",
                3,
                "grant-c3",
                None,
                ("timeout_ms",),
            ),
        ]

    async def revoke(self, grant: str, reason: str, who: Approver) -> None:
        self.revoked.append(grant)


async def run(ledger: Grants, *argv: str) -> list[dict[str, object]]:
    return await apply(
        cast(Ledger, ledger),
        parser().parse_args([argv[0], "app.bab", "deployment", *argv[1:]]),
    )


@pytest.mark.parametrize("reference", [GRANT, GRANT[:12], REQUEST, REQUEST[:12]])
async def test_revoke_takes_a_grant_id_or_a_request_id(reference: str) -> None:
    ledger = Grants()
    who = ("--as", "user:ops@example.com", "--reason", "stop")
    done = await run(ledger, "revoke", reference, *who)
    assert done == [{"request": REQUEST, "grant": GRANT, "status": "revoked"}]
    assert ledger.revoked == [GRANT]


async def test_list_unenforced_names_the_fields_of_approved_grants_only() -> None:
    (found,) = await run(Grants(), "list", "--unenforced", "--application", "desk")
    assert (found["request"], found["unenforced"]) == (REQUEST, ["timeout_ms"])


async def test_approve_does_not_take_a_grant_id() -> None:
    with pytest.raises(PermissionsError, match="unknown_request"):
        await run(Grants(), "approve", GRANT, "--as", "user:ops@example.com")


def test_a_templated_manifest_needs_a_resource(tmp_path: Path) -> None:
    manifest = tmp_path / "permissions.json"
    manifest.write_text(json.dumps({"requests": [{"key": "egress/host/<resource>"}]}))
    with pytest.raises(ValueError, match="pass --resource"):
        expected_keys(manifest, [])
    assert expected_keys(manifest, ["a"]) == {"egress/host/a"}
    manifest.write_text(json.dumps({"requests": [{"key": "secrets/use/x"}]}))
    assert expected_keys(manifest, []) == {"secrets/use/x"}
