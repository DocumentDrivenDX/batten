"""Prepared release artifact admission shared by optional deployment hosts."""

from io import BytesIO

from ._app_cli import _prepared
from ._bundle import _archive_contents, parse_json
from ._grants import may_call, refusal_notice, warn_refused
from ._observations import LocalObservations
from ._operations import release_operations
from ._release_entitlements import ReleaseEntitlements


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
    "LocalObservations",
    "ReleaseEntitlements",
    "may_call",
    "parse_json",
    "prepare_release",
    "refusal_notice",
    "release_operations",
    "warn_refused",
]
