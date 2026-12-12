from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from graphql_client import ARTIFACTS, CONFIG, DESK, DIGEST, DOCUMENTS, ROOT, SCHEMA

SCRIPT = Path("scripts/graphql_client.py")
QUERY = ARTIFACTS / "documentsRequestQuery.graphql.ts"
MUTATION = b"""
export const submit = graphql`
  mutation documentsSubmitMutation {
    submitRequest(title: "Example", invocationKey: "example") { status }
  }
`;
"""


def check(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(root / SCRIPT), "--check"],
        capture_output=True,
        text=True,
    )


def test_current() -> None:
    result = check(ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("file", "old", "new", "message"),
    [
        (SCHEMA, b"  title: String!\n", b"", "title"),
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
    ],
)
def test_stale_client(
    tmp_path: Path, file: Path, old: bytes, new: bytes | None, message: str
) -> None:
    for name in (
        SCRIPT,
        *(DESK / path for path in (SCHEMA, CONFIG, DOCUMENTS, DIGEST)),
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    shutil.copytree(ROOT / DESK / ARTIFACTS, tmp_path / DESK / ARTIFACTS)
    (tmp_path / "node_modules").symlink_to(
        ROOT / "node_modules", target_is_directory=True
    )
    target = tmp_path / DESK / file
    if new is None:
        target.unlink()
    else:
        original = target.read_bytes() if target.exists() else b""
        assert old in original
        target.write_bytes(original.replace(old, new, 1) if old else original + new)

    result = check(tmp_path)
    assert result.returncode != 0
    assert message in result.stdout + result.stderr
