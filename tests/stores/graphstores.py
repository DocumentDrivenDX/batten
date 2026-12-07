"""The graph store the conformance tests run against. `new_store` returns a new handle on
the same state, so a test can show that a second instance sees the first one's commits."""

from __future__ import annotations

from collections.abc import Callable

from batten.graph import Backend

new_store: Callable[[], Backend] | None = None


def make() -> Backend:
    assert new_store is not None, "no graph backend fixture is active"
    return new_store()
