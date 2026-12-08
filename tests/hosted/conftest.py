"""Fixtures for the hosted PostgreSQL tests (integration tier).

`lakebase_fake` starts a TLS cluster on an ephemeral loopback port, an exception to the
Unix-socket rule in AGENTS.md: TLS and password login cannot use a socket."""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from lakebase_fake import LakebaseFake, start


@pytest.fixture(scope="session")
def lakebase_fake() -> Iterator[LakebaseFake]:
    with tempfile.TemporaryDirectory(prefix="batten-tls-") as directory:
        fake = start(Path(directory))
        try:
            yield fake
        finally:
            fake.close()
