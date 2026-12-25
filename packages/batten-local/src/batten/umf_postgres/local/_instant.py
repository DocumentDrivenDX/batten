from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

_UTC = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z")


def parse_instant(text: str) -> datetime | None:
    found = _UTC.fullmatch(text)
    if found is None:
        return None
    try:
        base = datetime.fromisoformat(found[1]).replace(tzinfo=UTC)
    except ValueError:
        return None
    return base + timedelta(microseconds=int((found[2] or "0").ljust(9, "0")[:6]))
