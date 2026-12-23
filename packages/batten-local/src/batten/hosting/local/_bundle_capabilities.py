"""Hooks and capabilities for a bundled app (CONTRACT-015, SD-007 §2).

A `batten.bundle/2` release may carry TypeScript hook modules (`hooks/<operation>.mjs`)
and the capability settings it declares (`capabilities.json`). Both are members the
manifest pins, so the operator admits them with the manifest digest at initialization,
as it admits the worker. The local host binds storage itself (a directory per resource
under the store) and takes secrets and connections from the operator's profile files.
`capabilities.json` may also declare `reads`: operations with no worker action that the
release's own hook answers (`_bundle_reads`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import cast

from batten.capabilities import Hook, StorageBindingConfig
from batten.capabilities.compose import CapabilityBindings
from batten.nodehook import node_hook
from batten.storage import Limits, StorageError, StorageProvider, parse_requirements
from batten.storage.local import create_store, initialize

from ._bundle import HOOK, SETTINGS, parse_json
from ._bundle_reads import read_hook
from ._operations import Reads, Slots, parse_reads, parse_slots
from ._profile import load_profile
from ._release_entitlements import ReleaseEntitlements

# What a bundled app may declare on the local host: storage is bound here; secrets and
# connections come from the operator's profile; the directory comes from the release's fixture
# actors (`_directory.py`). Anything else is refused at start.
BINDABLE = frozenset({"storage", "secrets", "connections", "directory"})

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
    """What a release carries beyond the worker: hook modules, declared settings, and audit
    attributes, reads and entitlements, which need no binding."""

    hooks: Mapping[str, tuple[bytes, str]]
    settings: Mapping[str, object]
    slots: Slots = field(default_factory=dict)
    reads: Reads = field(default_factory=dict)
    entitled: ReleaseEntitlements = field(default_factory=ReleaseEntitlements)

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
        slots: Slots = {}
        reads: Reads = {}
        entitled = ReleaseEntitlements()
        if SETTINGS in files:
            parsed = parse_json(files[SETTINGS].decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("capabilities.json must be a JSON object")
            settings = dict(cast(dict[str, object], parsed))
            slots = parse_slots(settings.pop("audit", {}))
            reads = parse_reads(settings.pop("reads", {}))
            entitled = ReleaseEntitlements.take(settings)
            unbound = sorted(set(settings) - BINDABLE)
            if unbound:
                raise ValueError(
                    f"the bundled host cannot bind declared capabilities yet: {', '.join(unbound)}"
                )
        return cls(hooks, settings, slots, reads, entitled)

    def check_reads(self, actions: Sequence[str]) -> None:
        """Each read needs its hook module and an id no other operation has."""
        for name in self.reads:
            if name == "snapshot" or name in actions:
                raise ValueError(f"read {name} has the id of another operation")
            if name not in self.hooks:
                raise ValueError(f"read {name} has no hook module (hooks/{name}.mjs)")

    def write_hooks(
        self,
        root: Path,
        *,
        allow_ungated_network: bool = False,
        max_message_bytes: int = 1_048_576,
    ) -> dict[str, Hook]:
        """Write each admitted module under `root` and build its hook (digest re-checked).

        A read's hook is built to answer it: no worker action and no writes.

        `max_message_bytes` bounds each protocol message, the `start` carrying the call
        included."""
        if not self.hooks:
            return {}
        (root / "hooks").mkdir()
        built: dict[str, Hook] = {}
        for operation, (content, sha256) in self.hooks.items():
            path = root / "hooks" / f"{operation}.mjs"
            path.write_bytes(content)
            hook = node_hook(
                path,
                sha256,
                allow_ungated_network=allow_ungated_network,
                max_message_bytes=max_message_bytes,
            )
            built[operation] = read_hook(hook) if operation in self.reads else hook
        return built

    def resources(self) -> list[str]:
        """The declared storage resource names, validated before any directory is named.

        `parse_requirements` is the storage contract's own check (a name is letters, digits,
        `.`, `_` and `-`, so never a path). Names that differ only by case are refused: on a
        case-insensitive file system they would share one directory."""
        try:
            found = parse_requirements(self.settings.get("storage", ()))
        except (StorageError, TypeError):
            raise ValueError("capabilities.json declares invalid storage") from None
        names = [requirement.resource for requirement in found]
        if len({name.casefold() for name in names}) != len(names):
            raise ValueError(
                "capabilities.json storage resources must differ by more than case"
            )
        return names


@dataclass(frozen=True)
class BundleStorage:
    """The local stores for a release's declared storage: built first, made on demand.

    Building this touches no file system. `create` makes each store under `data/storage`;
    `prepare` opens them, and refuses one whose directory is missing (a store made at
    `--init` or `--readmit` is never silently replaced by an empty one)."""

    binding: StorageBindingConfig | None
    roots: Mapping[str, Path]

    async def create(self) -> None:
        for root in self.roots.values():
            if not root.exists():
                root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                await initialize(root)

    async def prepare(self) -> None:
        for resource, root in self.roots.items():
            if not root.is_dir():
                raise ValueError(f"storage for {resource} is missing; run --readmit")
        for store in self.stores():
            await store.prepare()

    def stores(self) -> tuple[StorageProvider, ...]:
        return () if self.binding is None else tuple(self.binding.resources.values())

    async def aclose(self) -> None:
        for store in self.stores():
            await store.aclose()


def bundle_storage(data: Path, resources: Sequence[str]) -> BundleStorage:
    """A local store per declared resource under `data/storage`, validated and not yet made."""
    base = data / "storage"
    roots: dict[str, Path] = {}
    for resource in resources:
        root = base / resource
        if not root.resolve().is_relative_to(base.resolve()):
            raise ValueError(f"storage resource {resource} leaves the store")
        roots[resource] = root
    if not roots:
        return BundleStorage(None, {})
    providers = {
        name: create_store(root, STORAGE_LIMITS) for name, root in roots.items()
    }
    return BundleStorage(StorageBindingConfig(providers), roots)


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
