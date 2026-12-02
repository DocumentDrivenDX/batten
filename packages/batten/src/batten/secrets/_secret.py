"""A secret value that never appears in text, encodings or diagnostics."""

from __future__ import annotations

from typing import NoReturn

REDACTED = "<secret redacted>"


class SecretsError(Exception):
    """A refusal that names the purpose and a code, never a value or a source."""

    def __init__(self, code: str, purpose: str | None = None) -> None:
        super().__init__(code if purpose is None else f"{code}: {purpose}")
        self.code = code
        self.purpose = purpose


class Secret:
    """Holds one value for one invocation. Only `reveal` returns it."""

    __slots__ = ("_value", "purpose")

    def __init__(self, purpose: str, value: str) -> None:
        self.purpose = purpose
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"Secret(purpose={self.purpose!r}, value={REDACTED!r})"

    def __str__(self) -> str:
        return REDACTED

    def __format__(self, spec: str) -> str:
        return REDACTED

    def __reduce__(self) -> NoReturn:
        raise TypeError("a Secret cannot be pickled or copied")

    def __bool__(self) -> bool:
        return True
