from __future__ import annotations

import hashlib

from batten.contracts import LOCAL_PERSON

LABEL = b"batten.fixture-person-id/1\x00"


def fixture_id(login: str) -> str:
    """The development id of a bundled app's fixture person: the same for the same login in
    every data directory, so a prepared release's rows can name it before anything is installed."""
    digest = hashlib.sha256(LABEL + login.encode()).hexdigest()
    return LOCAL_PERSON + digest[:32]


__all__ = ["fixture_id"]
