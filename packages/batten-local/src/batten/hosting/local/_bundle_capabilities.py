"""Hooks and capabilities for a bundled app (CONTRACT-015, SD-007 §2).

A `batten.bundle/2` release may carry TypeScript hook modules (`hooks/<operation>.mjs`)
and the capability settings it declares (`capabilities.json`). Both are members the
manifest pins, so the operator admits them with the manifest digest at initialization,
as it admits the worker. The local host binds storage itself (a directory per resource
under the store) and takes secrets and connections from the operator's profile files.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, cast

from batten.capabilities import Hook, StorageBindingConfig
from batten.capabilities.compose import CapabilityBindings
from batten.nodehook import node_hook
from batten.storage import Limits, StorageProvider
from batten.storage.local import create_store, initialize

from ._bundle import HOOK, SETTINGS, parse_json
from ._profile import load_profile

# What a bundled app may declare on the local host: storage is bound here; secrets and
# connections come from the operator's profile. Anything else is refused at start.
BINDABLE = frozenset({"storage", "secrets", "connections"})

_STORAGE = {
    "max_object_bytes": 64 << 20,
    "max_chunk_bytes": 1 << 20,
    "max_page_items": 1000,
    "max_scan_entries": 10_000,
    "max_key_bytes": 1024,
    "max_depth": 16,
    "max_cursor_bytes": 4096,
    "cursor_ttl_seconds": 600,
    "operation_timeout_ms": 30_000,
    "max_transfer_buffer_bytes": 16 << 20,
    "max_active_transfers": 16,
    "max_parts": 1000,
    "max_part_bytes": 16 << 20,
    "max_active_uploads": 16,
    "max_retained_uploads": 64,
    "upload_ttl_seconds": 3600,
    "max_parallel_parts": 4,
    "max_backend_requests_per_page": 16,
    "max_page_buffer_bytes": 8 << 20,
    "max_retry_attempts": 3,
}
STORAGE_LIMITS = Limits(**{f.name: _STORAGE[f.name] for f in fields(Limits)})


@dataclass(frozen=True)
class BundleCapabilities:
    """What a release carries beyond the worker: hook modules and declared settings."""

    hooks: Mapping[str, tuple[bytes, str]]
    settings: Mapping[str, object]

    @classmethod
    def read(
        cls, files: Mapping[str, bytes], pins: Mapping[str, str]
    ) -> BundleCapabilities:
        hooks: dict[str, tuple[bytes, str]] = {}
        for name, content in files.items():
            found = HOOK.fullmatch(name)
            if found is not None:
                hooks[found.group(1)] = (content, pins[name])
        settings: Mapping[str, object] = {}
        if SETTINGS in files:
            parsed = parse_json(files[SETTINGS].decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("capabilities.json must be a JSON object")
            settings = cast(dict[str, object], parsed)
            unbound = sorted(set(settings) - BINDABLE)
            if unbound:
                raise ValueError(
                    f"the bundled host cannot bind declared capabilities yet: {', '.join(unbound)}"
                )
        return cls(hooks, settings)

    def write_hooks(self, root: Path) -> dict[str, Hook]:
        """Write each admitted module under `root` and build its hook (digest re-checked)."""
        if not self.hooks:
            return {}
        (root / "hooks").mkdir()
        built: dict[str, Hook] = {}
        for operation, (content, sha256) in self.hooks.items():
            path = root / "hooks" / f"{operation}.mjs"
            path.write_bytes(content)
            built[operation] = node_hook(path, sha256)
        return built

    def resources(self) -> list[str]:
        declared = cast(Sequence[Mapping[str, Any]], self.settings.get("storage", ()))
        return [str(item["resource"]) for item in declared]


async def storage_binding(
    data: Path, resources: Sequence[str], *, init: bool
) -> StorageBindingConfig | None:
    """A local store per declared resource, under the app's store (made at --init)."""
    if not resources:
        return None
    providers: dict[str, StorageProvider] = {}
    for resource in resources:
        root = data / "storage" / resource
        if init or not root.exists():
            root.parent.mkdir(parents=True, exist_ok=True)
            await initialize(root)
        providers[resource] = create_store(root, STORAGE_LIMITS)
    return StorageBindingConfig(providers)


def bindings(
    profile: Sequence[Path], storage: StorageBindingConfig | None
) -> CapabilityBindings:
    """Secrets and connections from the operator's profile layers; storage bound here."""
    loaded = load_profile(profile) if profile else None
    if loaded is not None and (loaded.permissions or loaded.notify):
        raise ValueError(
            "the bundled host binds secrets and egress from profiles; not permissions or notify yet"
        )
    return CapabilityBindings(
        secrets=loaded.secrets if loaded else None,
        egress=loaded.egress if loaded else None,
        storage=storage,
    )
