"""What the optional deployment hosts share with the local host: the admission of a prepared
release, the observation log and the server that ends its streams as it stops."""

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
from ._companions import (
    Companion,
    CompanionListener,
    bind_companions,
    check_operations,
    serve_alongside,
)
from ._grants import may_call, refusal_notice, warn_refused
from ._observations import LocalObservations
from ._operations import release_operations
from ._server import DrainingServer


def prepare_release(raw: bytes):
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("bundle archive exceeds size limit")
    files = _archive_contents(BytesIO(raw))
    artifact, command, title, extras, grants = _prepared(files)
    if extras.hooks or extras.settings:
        carried = [*(f"hooks/{name}.mjs" for name in extras.hooks), *extras.settings]
        raise ValueError(
            "this host does not admit hook modules or capability settings from a bundle yet: "
            + ", ".join(sorted(carried))
        )
    source = files["application.umf.json"]
    return (
        artifact,
        command,
        title,
        source,
        grants,
        extras.slots,
        extras.entitled,
        extras.companions,
    )


__all__ = [
    "Companion",
    "CompanionListener",
    "DrainingServer",
    "TABLES",
    "LocalObservations",
    "TableRelease",
    "bind_companions",
    "check_operations",
    "may_call",
    "parse_json",
    "prepare_release",
    "refusal_notice",
    "release_operations",
    "serve_alongside",
    "table_release",
    "warn_refused",
    "with_operations",
]
