"""Local provider for `batten.executables/1` (CONTRACT-040): pinned programs in a fresh
directory, off the network by `sandbox-exec` on macOS or a network namespace on Linux."""

from ._isolation import Isolation, probe, profile
from ._runner import LocalRunner, digest_of

__all__ = ["Isolation", "LocalRunner", "digest_of", "probe", "profile"]
