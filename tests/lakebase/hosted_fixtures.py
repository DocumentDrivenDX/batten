from __future__ import annotations

from collections.abc import Iterator

import pytest
from lakebase_fake import LakebaseFake, cluster


@pytest.fixture(scope="session")
def lakebase_fake() -> Iterator[LakebaseFake]:
    with cluster() as fake:
        yield fake
