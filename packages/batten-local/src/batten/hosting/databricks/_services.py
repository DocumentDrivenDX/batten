from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from batten.services import (
    Catalog,
    ServicesError,
    parse_catalog,
    validate_catalog,
    verify_artifacts,
)

MAX_CATALOG = 4 * 1024 * 1024


@dataclass(frozen=True)
class ServicesBinding:
    catalog: Catalog
    deployment: str
    admitted: Callable[[str], bool]
    grants: Callable[[str, str], bool]


def load_catalog(
    path: Path, sha256: str, artifacts: Mapping[str, Path] | None = None
) -> Catalog:
    with path.open("rb") as stream:
        raw = stream.read(MAX_CATALOG + 1)
    if len(raw) > MAX_CATALOG:
        raise ServicesError("limit_exceeded", "catalog")
    if hashlib.sha256(raw).hexdigest() != sha256.lower():
        raise ServicesError("artifact_invalid", "catalog")
    try:
        body = json.loads(raw)
    except ValueError:
        raise ServicesError("declaration_invalid", "catalog") from None
    catalog = parse_catalog(body)
    validate_catalog(catalog)
    held = {name: file.read_bytes() for name, file in (artifacts or {}).items()}
    verify_artifacts(catalog, held)
    return catalog
