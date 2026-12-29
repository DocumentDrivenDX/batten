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
    defaults = {"allow_ungated_network": UNGATED, "max_request_bytes": None}
    return argparse.Namespace(**defaults | given)
