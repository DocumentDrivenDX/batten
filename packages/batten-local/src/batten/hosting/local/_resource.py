from __future__ import annotations

from typing import cast

from batten.contracts import Resource


def parse_resource(value: object) -> Resource:
    if not isinstance(value, dict) or set(value) != {"kind", "input", "action"}:
        raise ValueError("the release declares invalid resources")
    return Resource(**cast(dict[str, str], value))
