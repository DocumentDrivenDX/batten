"""Fixtures for the hosted PostgreSQL tests (integration tier).

`lakebase_fake` starts a TLS cluster on an ephemeral loopback port, an exception to the
Unix-socket rule in AGENTS.md: TLS and password login cannot use a socket."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from lakebase_fake import LakebaseFake, cluster


@pytest.fixture(scope="session")
def lakebase_fake() -> Iterator[LakebaseFake]:
    with cluster() as fake:
        yield fake
