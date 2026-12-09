"""The `lakebase_fake` fixture for the hosted PostgreSQL tests (integration tier).

It starts a TLS cluster on an ephemeral loopback port, an exception to the Unix-socket
rule in AGENTS.md: TLS and password login cannot use a socket. Test modules import it,
because a second `conftest` on the path would shadow the others."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from lakebase_fake import LakebaseFake, cluster


@pytest.fixture(scope="session")
def lakebase_fake() -> Iterator[LakebaseFake]:
    with cluster() as fake:
        yield fake
