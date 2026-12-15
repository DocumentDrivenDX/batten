"""Prepared release artifact admission shared by optional deployment hosts."""

from io import BytesIO

from ._app_cli import _prepared
from ._bundle import (
    TABLES,
    TableRelease,
    _archive_contents,
    parse_json,
    table_release,
    with_operations,
)
from ._grants import may_call, refusal_notice, warn_refused
from ._observations import LocalObservations
from ._operations import release_operations


def prepare_release(raw: bytes):
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("bundle archive exceeds size limit")
    files = _archive_contents(BytesIO(raw))
    artifact, command, title, extras, grants = _prepared(files)
    if extras.hooks or extras.settings:
        raise ValueError(
            "this host does not admit hook modules or capability settings from a bundle yet"
        )
    source = files["application.umf.json"]
    return artifact, command, title, source, grants, extras.slots, extras.entitled


__all__ = [
    "TABLES",
    "LocalObservations",
    "TableRelease",
    "may_call",
    "parse_json",
    "prepare_release",
    "refusal_notice",
    "release_operations",
    "table_release",
    "warn_refused",
    "with_operations",
]
