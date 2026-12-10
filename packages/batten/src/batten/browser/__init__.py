"""Portable `batten.browser/1`. Renders operator-approved pages inside the operator's sandbox."""

from ._client import (
    Authority,
    Browser,
    BrowserContext,
    Link,
    Sandbox,
    Source,
    SourceBinding,
    admit,
    create_browser,
    source,
)
from ._throttle import Throttle
from ._values import (
    BrowserError,
    Declaration,
    Job,
    Limits,
    Refused,
    Rendered,
    SourceSpec,
    host_ok,
    parse_declaration,
    split_entry,
)

__all__ = [
    "Authority",
    "Browser",
    "BrowserContext",
    "BrowserError",
    "Declaration",
    "Job",
    "Limits",
    "Link",
    "Refused",
    "Rendered",
    "Sandbox",
    "Source",
    "SourceBinding",
    "SourceSpec",
    "Throttle",
    "admit",
    "create_browser",
    "host_ok",
    "parse_declaration",
    "source",
    "split_entry",
]
