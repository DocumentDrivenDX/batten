from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

DEFAULT_LIFETIME = 3600.0


@dataclass(frozen=True)
class Me:
    """What the workspace says about a person who presents their own token: the workspace
    user id, the user name and the groups, as group id to display name."""

    id: str
    user: str
    groups: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Call:
    method: str
    path: str
    status: int


@dataclass(frozen=True)
class Fault:
    method: str
    path: str
    status: int
    after: float


class Clock:
    """Seconds since the epoch, moved only by the test once it calls `advance`."""

    def __init__(self) -> None:
        self._offset = 0.0

    def now(self) -> float:
        return time.time() + self._offset

    def advance(self, seconds: float) -> None:
        self._offset += seconds


class State:
    """The workspace as plain data: the people and service principals it knows, the tokens
    it has issued with their expiry, the faults set, and the calls it has answered. Routes
    read and change it under one lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.clock = Clock()
        self.tokens: dict[str, tuple[Me, float | None]] = {}
        self.clients: dict[str, tuple[str, Me, float]] = {}
        self.faults: list[Fault] = []
        self.calls: list[Call] = []
        self.apps: dict[str, tuple[str, str]] = {}

    def add_person(self, token: str, person: Me, lifetime: float | None = None) -> None:
        expires = None if lifetime is None else self.clock.now() + lifetime
        with self.lock:
            self.tokens[token] = (person, expires)

    def revoke(self, token: str) -> None:
        with self.lock:
            self.tokens.pop(token, None)

    def add_principal(
        self, application_id: str, lifetime: float = DEFAULT_LIFETIME
    ) -> str:
        """A service principal that signs in with its client id and the secret returned,
        and holds each token for `lifetime` seconds."""
        secret = secrets.token_urlsafe(24)
        number = int(hashlib.sha256(application_id.encode()).hexdigest()[:10], 16)
        with self.lock:
            self.clients[application_id] = (
                secret,
                Me(str(number), application_id),
                lifetime,
            )
        return secret

    def sign_in(self, application_id: str, secret: str) -> tuple[str, float] | None:
        with self.lock:
            found = self.clients.get(application_id)
            if found is None or not secrets.compare_digest(found[0], secret):
                return None
            token = secrets.token_urlsafe(24)
            self.tokens[token] = (found[1], self.clock.now() + found[2])
            return token, found[2]

    def who(self, token: str) -> Me | None:
        with self.lock:
            found = self.tokens.get(token)
        if found is None or (found[1] is not None and found[1] <= self.clock.now()):
            return None
        return found[0]

    def fail(self, method: str, path: str, status: int, after: float | None) -> None:
        moment = self.clock.now() if after is None else after
        with self.lock:
            self.faults.append(Fault(method, path, status, moment))

    def faulted(self, method: str, path: str) -> int | None:
        now = self.clock.now()
        with self.lock:
            for fault in self.faults:
                if (fault.method, fault.path) == (method, path) and fault.after <= now:
                    return fault.status
        return None

    def record(self, method: str, path: str, status: int) -> None:
        with self.lock:
            self.calls.append(Call(method, path, status))
