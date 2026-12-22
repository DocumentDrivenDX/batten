"""Declared purposes, host bindings and per-call resolution (CONTRACT-028)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Protocol

from ._secret import Secret, SecretsError

PURPOSE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")


@dataclass(frozen=True)
class SecretRequirement:
    purpose: str
    description: str
    required: bool = True


class SecretSource(Protocol):
    """Reads a value by key. Returns None when the key is absent."""

    async def read(self, key: str) -> str | None: ...


class Authority(Protocol):
    async def check(self, purpose: str) -> None: ...
    async def observe(self, purpose: str, outcome: str) -> None: ...


class Secrets(Protocol):
    async def resolve(self, purpose: str) -> Secret: ...


class SecretsContext(Protocol):
    def secrets(self) -> Secrets: ...


async def resolve(context: SecretsContext, purpose: str) -> Secret:
    return await context.secrets().resolve(purpose)


def parse_requirements(settings: object) -> tuple[SecretRequirement, ...]:
    """Validate `settings.secrets` as the schema in CONTRACT-028 describes."""
    if not isinstance(settings, Sequence) or isinstance(settings, (str, bytes)):
        raise SecretsError("invalid_requirement")
    found: list[SecretRequirement] = []
    for item in settings:
        found.append(_requirement(item))
    purposes = [entry.purpose for entry in found]
    if len(set(purposes)) != len(purposes):
        raise SecretsError("invalid_requirement")
    return tuple(found)


def _requirement(item: object) -> SecretRequirement:
    if not isinstance(item, Mapping) or not {"purpose", "description"} <= item.keys():
        raise SecretsError("invalid_requirement")
    if not set(item) <= {"purpose", "description", "required"}:
        raise SecretsError("invalid_requirement")
    purpose, description = item["purpose"], item["description"]
    required = item.get("required", True)
    valid = (
        isinstance(purpose, str)
        and PURPOSE.fullmatch(purpose) is not None
        and isinstance(description, str)
        and description != ""
        and isinstance(required, bool)
    )
    if not valid:
        raise SecretsError("invalid_requirement")
    return SecretRequirement(str(purpose), str(description), bool(required))


class _Resolver:
    def __init__(
        self,
        declared: Mapping[str, SecretRequirement],
        bindings: Mapping[str, str],
        source: SecretSource,
        authority: Authority | None,
    ) -> None:
        self._declared = declared
        self._bindings = bindings
        self._source = source
        self._authority = authority

    async def resolve(self, purpose: str) -> Secret:
        label = _audit_purpose(purpose)
        try:
            if purpose not in self._declared:
                raise SecretsError("unknown_secret_purpose", label)
            if self._authority is not None:
                await self._authority.check(purpose)
            secret = await self._read(purpose)
        except SecretsError as error:
            with suppress(Exception):
                await self._observe(label, error.code)
            raise
        try:
            await self._observe(purpose, "resolved")
        except Exception:
            del secret
            raise SecretsError("audit_unavailable", purpose) from None
        except BaseException:
            del secret
            raise
        return secret

    async def _read(self, purpose: str) -> Secret:
        key = self._bindings.get(purpose)
        if key is None:
            raise SecretsError("secret_unavailable", purpose)
        try:
            value = await self._source.read(key)
        except SecretsError:
            raise
        except Exception:
            # The source's own message may name a location; report the purpose only.
            raise SecretsError("secret_unavailable", purpose) from None
        if value is None:
            raise SecretsError("secret_unavailable", purpose)
        return Secret(purpose, value)

    async def _observe(self, purpose: str, outcome: str) -> None:
        if self._authority is not None:
            await self._authority.observe(purpose, outcome)


def _audit_purpose(purpose: str) -> str:
    return (
        purpose
        if isinstance(purpose, str) and PURPOSE.fullmatch(purpose) is not None
        else "-"
    )


def create_secrets(
    requirements: Sequence[SecretRequirement],
    bindings: Mapping[str, str],
    source: SecretSource,
    authority: Authority | None = None,
) -> Secrets:
    """Admit the declarations against the host's bindings and return a resolver.

    A required purpose with no binding refuses admission as `capability_unavailable`.
    """
    declared = {entry.purpose: entry for entry in requirements}
    for entry in requirements:
        if entry.required and entry.purpose not in bindings:
            raise SecretsError("capability_unavailable", entry.purpose)
    unknown = set(bindings) - declared.keys()
    if unknown:
        raise SecretsError("unknown_secret_purpose", sorted(unknown)[0])
    return _Resolver(declared, dict(bindings), source, authority)
