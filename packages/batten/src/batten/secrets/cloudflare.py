"""Read operator-selected secret bindings from a Python Worker's env."""

import re

_BINDING_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


class CloudflareSecretSource:
    """Read a text binding by name through the Worker's env proxy."""

    def __init__(self, env: object) -> None:
        self._env = env

    async def read(self, key: str) -> str | None:
        if _BINDING_NAME.fullmatch(key) is None:
            return None
        value = getattr(self._env, key, None)
        return value if isinstance(value, str) else None


__all__ = ["CloudflareSecretSource"]
