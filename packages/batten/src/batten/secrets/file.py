"""Local file secret source: one file per key in a host-chosen directory (ADR-006)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class FileSecretSource:
    def __init__(self, directory: Path) -> None:
        self._directory = Path(directory)

    async def read(self, key: str) -> str | None:
        if KEY.fullmatch(key) is None or ".." in key:
            return None
        return await asyncio.to_thread(self._read, key)

    def _read(self, key: str) -> str | None:
        try:
            root = self._directory.resolve()
            path = (root / key).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                return None
            return path.read_text(encoding="utf-8").rstrip("\r\n")
        except OSError:
            return None


__all__ = ["FileSecretSource"]
