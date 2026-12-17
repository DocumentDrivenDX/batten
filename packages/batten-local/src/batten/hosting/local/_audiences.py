"""The file that keeps a local host's realtime audiences in its data directory."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from batten.realtime import Audience

AUDIENCES_FILE = "realtime-audiences.json"


def read_audiences(path: Path) -> dict[str, Audience]:
    """`{"audiences": {"<channel>": "everyone" | ["<subject>", ...]}}`; errors name no values."""
    document = json.loads(path.read_text(encoding="utf-8"))
    found = document.get("audiences") if isinstance(document, dict) else None
    if not isinstance(found, dict) or set(document) != {"audiences"}:
        raise ValueError("realtime audiences file must hold only an audiences object")
    audiences: dict[str, Audience] = {}
    for channel, who in found.items():
        if who == "everyone":
            audiences[str(channel)] = "everyone"
        elif isinstance(who, list) and all(isinstance(s, str) for s in who):
            audiences[str(channel)] = frozenset(who)
        else:
            raise ValueError(f"realtime audience of {channel} is not valid")
    return audiences


def write_audiences(path: Path, audiences: Mapping[str, Audience]) -> None:
    shown = {
        channel: who if who == "everyone" else sorted(who)
        for channel, who in audiences.items()
    }
    path.write_text(json.dumps({"audiences": shown}, indent=2) + "\n", encoding="utf-8")
