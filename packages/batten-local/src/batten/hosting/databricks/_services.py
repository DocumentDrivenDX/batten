"""The service catalog a deployed host serves: an operator-supplied file, pinned by SHA-256 in
the operator's code and verified once at startup. There is no discovery; changing the catalog
is a new pin, a redeploy, and new binding revisions (every old evidence digest is then stale)."""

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
    """What the operator supplies for `service_binding`; the host adds the store.

    `admitted` says whether a providing application revision is still admitted, and
    `grants(subject, export)` whether the person may use the export; both are synchronous, so
    anything that needs a lookup (a group) is expanded before the call."""

    catalog: Catalog
    deployment: str
    admitted: Callable[[str], bool]
    grants: Callable[[str, str], bool]


def load_catalog(
    path: Path, sha256: str, artifacts: Mapping[str, Path] | None = None
) -> Catalog:
    """Read `path`, refuse unless its bytes have `sha256`, then parse and validate the
    catalog and check every original artifact against its recorded digest."""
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
