from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from graphql_client import (
    ARTIFACTS,
    CONFIG,
    DESK,
    DIGEST,
    DOCUMENTS,
    ROOT,
    SCHEMA,
    client_files,
)

try:
    CI = bool(os.environ["CI"])
except KeyError:
    CI = False

pytestmark = pytest.mark.skipif(
    not CI and shutil.which("bun") is None,
    reason="Bun is required for the Relay compiler. Run bun install --frozen-lockfile.",
)

SCRIPT = Path("scripts/graphql_client.py")
QUERY = ARTIFACTS / "documentsRequestQuery.graphql.ts"
MUTATION = b"""
export const submit = graphql`
  mutation documentsSubmitMutation {
    submitRequest(title: "Example", invocationKey: "example") { status }
  }
`;
"""


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    for name in (
        SCRIPT,
        *(DESK / path for path in (SCHEMA, CONFIG, DOCUMENTS, DIGEST)),
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    shutil.copytree(ROOT / DESK / ARTIFACTS, tmp_path / DESK / ARTIFACTS)
    return tmp_path


@pytest.mark.parametrize(
    ("file", "old", "new", "message"),
    [
        (SCHEMA, b"  title: String!\n", b"", "no field `title`"),
        (
            SCHEMA,
            b"type Query",
            b"# Compatible SDL edit\ntype Query",
            "schema-digest.ts",
        ),
        (DOCUMENTS, b"  query", b"\n  query", "schema-digest.ts"),
        (
            DOCUMENTS,
            b"    request(id: $id) {",
            b"    request(id: $id) {\n      __typename",
            QUERY.name,
        ),
        (QUERY, b"export default", b"// edited\nexport default", QUERY.name),
        (QUERY, b"", None, QUERY.name),
        (ARTIFACTS / "old.graphql.ts", b"", b"// old\n", "old.graphql.ts"),
        (DIGEST, b'schemaDigest = "', b'schemaDigest = "0', "schema-digest.ts"),
        (DOCUMENTS, b"", MUTATION, "Only GraphQL queries"),
        (
            Path("web/extra.ts"),
            b"",
            MUTATION.replace(b"documentsSubmit", b"extraSubmit"),
            "Only GraphQL queries",
        ),
    ],
)
def test_stale_client(
    checkout: Path, file: Path, old: bytes, new: bytes | None, message: str
) -> None:
    (checkout / "node_modules").symlink_to(
        ROOT / "node_modules", target_is_directory=True
    )
    target = checkout / DESK / file
    if new is None:
        target.unlink()
    else:
        original = target.read_bytes() if target.exists() else b""
        assert old in original
        target.write_bytes(original.replace(old, new, 1) if old else original + new)

    result = subprocess.run(
        [sys.executable, str(checkout / SCRIPT), "--check"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert message in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("command", "message"),
    [("kill -KILL $$", "SIGKILL"), ("exit 0", "no GraphQL query artifacts")],
)
def test_regeneration_preserves_client_when_compiler_produces_nothing(
    checkout: Path, command: str, message: str
) -> None:
    package = checkout / "node_modules/relay-compiler"
    package.mkdir(parents=True)
    (package / "index.js").write_text(
        'module.exports = require("path").join(__dirname, "relay");'
    )
    binary = package / "relay"
    binary.write_text(f'#!/bin/sh\n[ "$FORCE_NO_WATCHMAN" = 1 ] || exit 2\n{command}\n')
    binary.chmod(0o755)
    before = client_files(checkout / DESK)

    result = subprocess.run(
        [sys.executable, str(checkout / SCRIPT)], capture_output=True, text=True
    )
    assert result.returncode != 0
    assert message in result.stderr
    assert client_files(checkout / DESK) == before
