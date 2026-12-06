"""`chrome-headless-shell` as a `batten.browser/1` sandbox provider (stdlib only).

Native: it launches a process, so it lives beside the local host and not in portable
`batten.browser`."""

from ._pin import BinaryPin
from ._policy import AddressPolicy, Resolver
from ._sandbox import ChromiumSandbox
from .config import ChromiumConfig, SourceConfig, build_browser_binding

__all__ = [
    "AddressPolicy",
    "BinaryPin",
    "ChromiumConfig",
    "ChromiumSandbox",
    "Resolver",
    "SourceConfig",
    "build_browser_binding",
]
