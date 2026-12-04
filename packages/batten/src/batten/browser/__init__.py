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
    parse_declaration,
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
    "parse_declaration",
    "source",
]
