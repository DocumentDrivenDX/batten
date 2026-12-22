"""Layered typed JSON files for capability bindings (ADR-006): later layers win."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from batten.capabilities import EgressBinding, NotifyBindingConfig, SecretsBinding
from batten.network.egress import Caps
from batten.network.egress.https import HttpsTransport
from batten.notify.memory import MemoryDirectory, MemorySendLedger
from batten.secrets import SecretSource
from batten.secrets.databricks import DatabricksScopeSource
from batten.secrets.file import FileSecretSource

from ._notify import build_notify

TOP = {"secrets", "egress", "permissions", "notify"}
NOTIFY = {"channels", "directory"}
PERMISSIONS = {"mode", "ledger"}
SECRETS = {"purposes", "directory", "databricks_scope"}
EGRESS = {
    "timeout_ms",
    "response_bytes",
    "approved_hosts",
    "secret_hosts",
    "allow_private_hosts",
    "public_fetch",
}


@dataclass(frozen=True)
class PermissionsProfile:
    """Local default-allow: every request is approved as `local-default` and logged in the
    ledger at `ledger`. The only mode; a reviewed ledger is bound in code."""

    ledger: Path


@dataclass(frozen=True)
class CapabilityProfile:
    secrets: SecretsBinding | None
    egress: EgressBinding | None
    permissions: PermissionsProfile | None = None
    notify: NotifyBindingConfig | None = None


def _merge(base: dict[str, object], layer: Mapping[str, object]) -> dict[str, object]:
    for key, value in layer.items():
        current = base.get(key)
        if isinstance(value, Mapping) and isinstance(current, dict):
            _merge(
                cast("dict[str, object]", current), cast("Mapping[str, object]", value)
            )
        else:
            base[key] = value
    return base


def _unknown(path: str, found: Mapping[str, object], allowed: set[str]) -> None:
    extra = sorted(set(found) - allowed)
    if extra:  # name the field, never its value
        raise ValueError(f"unknown profile field {path}{extra[0]}")


def _mapping(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"profile field {name} must be an object")
    return cast("Mapping[str, object]", value)


def _read_layers(layers: Sequence[Path]) -> dict[str, object]:
    merged: dict[str, object] = {}
    for layer in layers:
        try:
            document = json.loads(Path(layer).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError(f"profile layer {Path(layer).name} unreadable") from None
        _merge(merged, _mapping(document, Path(layer).name))
    return merged


def _secrets(
    section: Mapping[str, object],
    databricks_get: Callable[[str, str], str | None] | None,
) -> SecretsBinding:
    _unknown("secrets.", section, SECRETS)
    purposes = _mapping(section.get("purposes", {}), "secrets.purposes")
    if not all(isinstance(key, str) for key in purposes.values()):
        raise ValueError("profile field secrets.purposes must map to keys")
    directory, scope = section.get("directory"), section.get("databricks_scope")
    if (directory is None) == (scope is None):
        raise ValueError(
            "profile needs exactly one of secrets.directory, databricks_scope"
        )
    source: SecretSource
    if isinstance(directory, str) and Path(directory).is_absolute():
        source = FileSecretSource(Path(directory))
    elif isinstance(scope, str) and databricks_get is not None:
        source = DatabricksScopeSource(scope, databricks_get)
    else:
        raise ValueError("profile secrets source is invalid or has no client")
    return SecretsBinding({k: cast("str", v) for k, v in purposes.items()}, source)


def _egress(section: Mapping[str, object]) -> EgressBinding:
    _unknown("egress.", section, EGRESS)
    defaults = Caps()
    timeout = section.get("timeout_ms", defaults.timeout_ms)
    size = section.get("response_bytes", defaults.response_bytes)
    hosts = section.get("approved_hosts")
    numbers = (timeout, size)
    if not all(type(n) is int and n > 0 for n in numbers):
        raise ValueError("profile egress limits must be positive integers")
    approved = _hosts(hosts, "approved_hosts") if hosts is not None else frozenset()
    paired = section.get("secret_hosts", {})
    if not isinstance(paired, dict):
        raise ValueError("profile field egress.secret_hosts must be an object")
    secret_hosts = {
        str(purpose): _hosts(names, "secret_hosts")
        for purpose, names in cast("dict[str, object]", paired).items()
    }
    private = section.get("allow_private_hosts", False)
    if type(private) is not bool:
        raise ValueError("profile field egress.allow_private_hosts must be a boolean")
    caps = Caps(
        cast("int", timeout),
        cast("int", size),
        approved,
        secret_hosts,
        public_fetch=_public_fetch(section.get("public_fetch", {})),
    )
    return EgressBinding(HttpsTransport(allow_private_hosts=private), caps)


def _public_fetch(value: object) -> dict[str, int]:
    """Public-fetch connection ids, each with the most fetches a minute allowed."""
    if not isinstance(value, dict):
        raise ValueError("profile field egress.public_fetch must be an object")
    found: dict[str, int] = {}
    for name, rate in cast("dict[object, object]", value).items():
        if not isinstance(name, str) or type(rate) is not int or rate < 1:
            raise ValueError(
                "profile field egress.public_fetch maps connection ids to positive integers"
            )
        found[name] = rate
    return found


def _hosts(value: object, field: str) -> frozenset[str]:
    if not isinstance(value, list) or not all(
        isinstance(h, str) for h in cast("list[object]", value)
    ):
        raise ValueError(f"profile field egress.{field} must be a list")
    return frozenset(cast("list[str]", value))


def _permissions(section: Mapping[str, object]) -> PermissionsProfile:
    _unknown("permissions.", section, PERMISSIONS)
    ledger = section.get("ledger")
    if section.get("mode") != "default-allow":
        raise ValueError("profile permissions.mode must be default-allow")
    if not isinstance(ledger, str) or not Path(ledger).is_absolute():
        raise ValueError("profile permissions.ledger must be an absolute path")
    return PermissionsProfile(Path(ledger))


class _NoSecrets:
    async def read(self, key: str) -> str | None:
        return None


def _notify(
    section: Mapping[str, object], secrets: SecretsBinding | None
) -> NotifyBindingConfig:
    """Channels as `build_notify` reads them, plus `directory`: identity to `{email, chat}`.
    A credential names a purpose from `secrets.purposes`. Keys live in memory unless the
    application binds a durable ledger."""
    _unknown("notify.", section, NOTIFY)
    people = _mapping(section.get("directory", {}), "notify.directory")
    addresses: dict[tuple[str, str], str] = {}
    for who, entry in people.items():
        fields = _mapping(entry, "notify.directory")
        _unknown("notify.directory.", fields, {"email", "chat"})
        for kind, value in fields.items():
            if not isinstance(value, str) or not value:
                raise ValueError("profile field notify.directory entries must be text")
            addresses[(who, "email" if kind == "email" else "chat")] = value
    return build_notify(
        {"channels": section.get("channels", {})},
        ledger=MemorySendLedger(),
        directory=MemoryDirectory(addresses),
        secrets=secrets.source if secrets is not None else _NoSecrets(),
        key_for=secrets.bindings if secrets is not None else {},
        transport=HttpsTransport(),
    ).binding


def load_profile(
    layers: Sequence[Path],
    *,
    databricks_get: Callable[[str, str], str | None] | None = None,
) -> CapabilityProfile:
    """Merge the ordered layers and build bindings. Errors name fields, never values."""
    merged = _read_layers(layers)
    _unknown("", merged, TOP)
    secrets = merged.get("secrets")
    egress = merged.get("egress")
    permissions = merged.get("permissions")
    notify = merged.get("notify")
    secrets_binding = (
        _secrets(_mapping(secrets, "secrets"), databricks_get)
        if secrets is not None
        else None
    )
    return CapabilityProfile(
        secrets_binding,
        _egress(_mapping(egress, "egress")) if egress is not None else None,
        _permissions(_mapping(permissions, "permissions"))
        if permissions is not None
        else None,
        _notify(_mapping(notify, "notify"), secrets_binding)
        if notify is not None
        else None,
    )


__all__ = ["CapabilityProfile", "PermissionsProfile", "load_profile"]
