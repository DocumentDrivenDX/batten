"""Opt-in for the hook-running Node on a runner whose Node does not gate the network.

The worker refuses a Node before 25 unless `allow_ungated_network` is set; tests that
need a working worker pass `UNGATED`, which is True only where that refusal would fire."""

from __future__ import annotations

import argparse
from typing import Any

from batten.nodehook._node import locate


def _gates_network() -> bool:
    try:
        return locate(None).gates_network
    except ValueError:
        return False


UNGATED = not _gates_network()


def cli_args(**given: Any) -> argparse.Namespace:
    """A hand-built CLI namespace that carries the `allow_ungated_network` option."""
    return argparse.Namespace(allow_ungated_network=UNGATED, **given)
