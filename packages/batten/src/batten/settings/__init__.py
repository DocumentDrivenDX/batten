from __future__ import annotations

import re
from typing import Protocol

__all__ = [
    "WAREHOUSE",
    "SettingsError",
    "Store",
    "check_application",
    "check_setting",
]

WAREHOUSE = "warehouse"
APPLICATION = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}")
NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
_PERSON_BYTES = 261


class SettingsError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Store(Protocol):
    async def get(self, person: str, name: str) -> str | None: ...

    async def put(self, person: str, name: str, value: str) -> None: ...


def check_application(application: str) -> str:
    if not isinstance(application, str) or APPLICATION.fullmatch(application) is None:
        raise SettingsError("invalid_request")
    return application


def check_setting(person: str, name: str, value: str | None = None) -> None:
    if (
        not isinstance(person, str)
        or not 1 <= len(person.encode()) <= _PERSON_BYTES
        or any(ord(c) < 32 for c in person)
        or not isinstance(name, str)
        or NAME.fullmatch(name) is None
    ):
        raise SettingsError("invalid_request")
    if value is None:
        return
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or any(c.isspace() or ord(c) < 32 for c in value)
    ):
        raise SettingsError("invalid_request")
