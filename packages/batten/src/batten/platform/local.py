"""A local-files provider: packages are written under a root directory.

Format `batten.local.files/1`. Each package becomes `root/<package>/` holding its source
files and a `.batten-digest` marker. An output is ready when its native directory exists.
Externally owned resources are directories the operator binds by relative path.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
from collections.abc import Mapping
from pathlib import Path

from batten.platform import AssetError, Observed, Ref

FORMAT = ("batten.local.files", "1")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*")
_MARKER = ".batten-digest"


class LocalFilesProvider:
    name = "batten.platform.local"
    formats = frozenset({FORMAT})

    def __init__(
        self, root: Path, grants: Mapping[str, frozenset[str]] | None = None
    ) -> None:
        self._root = root
        self._grants = grants

    def _dir(self, name: str) -> Path:
        if _NAME.fullmatch(name) is None:
            raise AssetError("asset_invalid", "name")
        return self._root / name

    async def revision(self) -> str:
        def work() -> str:
            marks = sorted(p.read_text() for p in self._root.glob(f"*/{_MARKER}"))
            return hashlib.sha256("\n".join(marks).encode()).hexdigest()

        return await asyncio.to_thread(work)

    async def observe(self, package: str) -> Observed | None:
        mark = self._dir(package) / _MARKER

        def work() -> Observed | None:
            if not mark.is_file():
                return None
            return Observed(json.loads(mark.read_text())["digest"], package)

        return await asyncio.to_thread(work)

    async def deploy(
        self, package: str, digest: str, files: Mapping[str, bytes]
    ) -> str:
        target = self._dir(package)

        def work() -> str:
            staging = target.with_name(target.name + ".staging")
            shutil.rmtree(staging, ignore_errors=True)
            for name, body in files.items():
                path = staging / self._safe(name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
            (staging / _MARKER).write_text(json.dumps({"digest": digest}))
            shutil.rmtree(target, ignore_errors=True)
            staging.replace(target)
            return package

        return await asyncio.to_thread(work)

    @staticmethod
    def _safe(name: str) -> str:
        if _NAME.fullmatch(name) is None:
            raise AssetError("asset_invalid", "source name")
        return name

    async def ready(self, ref: str, predicate: Ref) -> bool:
        return await asyncio.to_thread(self._dir(ref).is_dir)

    async def check(self, package: str, files: Mapping[str, bytes]) -> None:
        self._dir(package)
        for name in files:
            self._safe(name)

    def supports_predicates(self, predicates: set[Ref]) -> bool:
        return True  # existence is the only check

    def output(self, native: str, output: str) -> str:
        return native

    def opaque(self, ref: str) -> str:
        return ref

    async def run_phase(
        self, package: str, digest: str, phase: str, run_key: str
    ) -> str:
        raise AssetError("asset_unsupported", "initialization phase")

    async def permits(self, ref: str, access: tuple[str, ...]) -> bool:
        if self._grants is None:
            return True
        return set(access) <= self._grants.get(ref, frozenset())


__all__ = ["FORMAT", "LocalFilesProvider"]
