from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping, MutableMapping
from pathlib import Path
from types import TracebackType

from ._server import Server
from ._shim import write_shim
from ._state import DEFAULT_LIFETIME, Call, Me, State

PREFIXES = ("DATABRICKS_", "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR")
KEPT = ("DATABRICKS_APP_",)


class FakeWorkspace:
    """A workspace that answers over HTTPS, on a loopback port, as the real one does: the
    person's own read (SCIM `Me`) and the machine-to-machine sign-in of a service principal.
    Product code reaches it with its own client, at this address.

    Entering it starts the server and points this process at it with `env()`; leaving it
    puts every variable back. The server can run in a process of its own instead
    (`python -m batten.testing.workspace up --state DIR`). Its Python interface sets up,
    inspects and breaks things; it never answers a call. `apps` is a dict of App name to
    (url, creator) that `GET /api/2.0/apps/{name}` answers from; a test fills it in later."""

    def __init__(
        self,
        *,
        principal: str | None = None,
        people: Mapping[str, Me] | None = None,
        apps: dict[str, tuple[str, str]] | None = None,
    ) -> None:
        self._state = State()
        if apps is not None:
            self._state.apps = apps
        self._principals: dict[str, str] = {}
        self._default = principal
        for token, person in (people or {}).items():
            self._state.add_person(token, person)
        if principal is not None:
            self.add_principal(principal)
        self._server = Server(self._state)
        self._saved: dict[str, str | None] = {}
        self._environ: MutableMapping[str, str] = os.environ
        self._scratch = tempfile.TemporaryDirectory()

    @property
    def host(self) -> str:
        """The bare workspace host: an address and a port."""
        return self._server.host

    @property
    def url(self) -> str:
        return self._server.url

    @property
    def ca_file(self) -> Path:
        return self._server.ca_file

    @property
    def calls(self) -> list[Call]:
        """The calls answered so far, by method, path and status."""
        return list(self._state.calls)

    def add_person(self, token: str, person: Me, lifetime: float | None = None) -> None:
        self._state.add_person(token, person, lifetime)

    def revoke(self, token: str) -> None:
        self._state.revoke(token)

    def add_principal(
        self, application_id: str, lifetime: float = DEFAULT_LIFETIME
    ) -> str:
        """A service principal that signs in with its client id and the secret returned."""
        secret = self._state.add_principal(application_id, lifetime)
        self._principals[application_id] = secret
        self._default = self._default or application_id
        return secret

    def advance(self, seconds: float) -> None:
        """Moves the workspace's clock; tokens expire against it."""
        self._state.clock.advance(seconds)

    def advance_to(self, seconds: float) -> float:
        """The workspace's time `seconds` from now, for `fail(..., after=...)`."""
        return self._state.clock.now() + seconds

    def fail(
        self, method: str, path: str, status: int = 500, after: float | None = None
    ) -> None:
        """Makes the named route answer `status`, from `after` seconds on the workspace's
        clock (now, when omitted)."""
        self._state.fail(method, path, status, after)

    def env(
        self, principal: str | None = None, *, shim: Path | None = None
    ) -> dict[str, str]:
        """The variables that point a process at this workspace, signed in as `principal`
        (the first one given when omitted). Given a directory as `shim`, it writes a
        `databricks` command there, with the settings it reads beside it, that answers
        `auth token` and `apps get` from this workspace, and puts the directory first on
        `PATH`."""
        chosen = principal or self._default
        found = {
            "DATABRICKS_HOST": self.url,
            "DATABRICKS_CONFIG_FILE": str(Path(self._scratch.name) / "none.cfg"),
            "REQUESTS_CA_BUNDLE": str(self.ca_file),
            "SSL_CERT_FILE": str(self.ca_file),
        }
        if chosen is not None:
            found |= {
                "DATABRICKS_AUTH_TYPE": "oauth-m2m",
                "DATABRICKS_CLIENT_ID": chosen,
                "DATABRICKS_CLIENT_SECRET": self._principals[chosen],
            }
        if shim is not None:
            write_shim(
                shim,
                {
                    "url": self.url,
                    "client_id": chosen or "",
                    "client_secret": self._principals.get(chosen or "", ""),
                    "ca": str(self.ca_file),
                },
            )
            found["PATH"] = f"{shim}{os.pathsep}{os.environ.get('PATH', '')}"
        return found

    def __enter__(self) -> FakeWorkspace:
        self._server.start()
        given = self.env()
        self._environ = os.environ
        self._saved = {
            name: self._environ.get(name)
            for name in {*given, *self._environ}
            if name.startswith(PREFIXES) and not name.startswith(KEPT)
        }
        for name in self._saved:
            self._environ.pop(name, None)
        self._environ.update(given)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        for name in self.env():
            self._environ.pop(name, None)
        self._environ.update({k: v for k, v in self._saved.items() if v is not None})
        self._server.stop()
        self._scratch.cleanup()

    def __repr__(self) -> str:
        return f"FakeWorkspace({self.host!r})"
