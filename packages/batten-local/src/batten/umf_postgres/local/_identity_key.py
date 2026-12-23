"""The signing key of a shared table installation (SD-035 3.2). The installer generates it and
writes it to two places only: UMF's key table, as a bound parameter, and the host's secret
store. It is never printed or logged; commands show its id and a fingerprint, from which the
key cannot be recovered."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from psycopg import sql

SHARED = "umf.signed-identity/0.1"
FINGERPRINT_LABEL = b"batten.identity-key-fingerprint/1\x00"
KEY_ID = re.compile(r"[a-z0-9_-]{1,32}")
SECRET = re.compile(r"(?P<id>[a-z0-9_-]{1,32})\.(?P<key>[A-Za-z0-9_-]{43})")
SCOPE_KEY = re.compile(
    r"(?P<scope>[A-Za-z0-9_.@-]{1,128})/(?P<key>[A-Za-z0-9_.-]{1,128})"
)
STORE_FAILED = "identity_key_store_failed: the host's secret store refused the key"


def shared_profile(configuration: dict[str, Any]) -> bool:
    return configuration.get("identityProfile") == SHARED


def new_key() -> tuple[str, bytes]:
    return "k" + secrets.token_hex(8), secrets.token_bytes(32)


def fingerprint(key: bytes) -> str:
    """SHA-256 of the key under a fixed label: shows that two places hold the same key."""
    return hashlib.sha256(FINGERPRINT_LABEL + key).hexdigest()


def encode(key_id: str, key: bytes) -> str:
    """The secret's text: the key id and the 32-byte key, base64url without padding."""
    if not KEY_ID.fullmatch(key_id) or len(key) != 32:
        raise ValueError("malformed identity key")
    return key_id + "." + base64.urlsafe_b64encode(key).decode().rstrip("=")


def decode(value: str) -> tuple[str, bytes]:
    """The key id and key the host signs with. The message never carries the value."""
    match = SECRET.fullmatch(value.strip())
    if match is None:
        raise ValueError("malformed identity key secret")
    return match["id"], base64.urlsafe_b64decode(match["key"] + "=")


class KeyStore(Protocol):
    """Where the host reads the key. `put` replaces what is there; `discard` removes it."""

    def put(self, value: str) -> None: ...

    def discard(self) -> None: ...


class FileKeyStore:
    """A file only its owner can read or write, for the local host. Written whole or not at
    all: a new file beside it, then renamed over it."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def put(self, value: str) -> None:
        directory = self.path.parent
        if not directory.is_dir():
            raise ValueError("identity key file: the directory does not exist")
        handle, staged = tempfile.mkstemp(dir=directory, prefix=".identity-key-")
        try:
            os.fchmod(handle, 0o600)
            os.write(handle, value.encode() + b"\n")
            os.fsync(handle)
        finally:
            os.close(handle)
        try:
            os.replace(staged, self.path)
        except OSError:
            Path(staged).unlink(missing_ok=True)
            raise

    def discard(self) -> None:
        self.path.unlink(missing_ok=True)


class DatabricksKeyStore:
    """One key in a Databricks secret scope, through `client()`, the workspace's secrets API
    under the operator's sign-in. A refusal carries a code only: the SDK's text can name the
    workspace."""

    def __init__(self, target: str, client: Callable[[], Any]) -> None:
        match = SCOPE_KEY.fullmatch(target)
        if match is None:
            raise ValueError("identity key secret: expected SCOPE/KEY")
        self.scope, self.key = match["scope"], match["key"]
        self._client = client

    def put(self, value: str) -> None:
        try:
            self._client().put_secret(self.scope, self.key, string_value=value)
        except Exception:
            raise ValueError(STORE_FAILED) from None

    def discard(self) -> None:
        try:
            self._client().delete_secret(self.scope, self.key)
        except Exception:
            raise ValueError(STORE_FAILED) from None


def _runtime() -> Any:
    try:
        import umf_migration_runtime
    except ImportError:
        raise ValueError(
            "install the pinned UMF migration runtime for prepared migrations"
        ) from None
    return umf_migration_runtime


def write_key(
    admin: Any, configuration: dict[str, Any], key_id: str, key: bytes
) -> None:
    """Add one key to the installation's key table, as its owner, in the caller's transaction.
    UMF refuses while the session's settings could log the key (`identity-key-logged`)."""
    runtime = _runtime()
    admin.execute(
        sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(configuration["ownerRole"]))
    )
    try:
        runtime.write_identity_key(admin, configuration["schema"], key_id, key)
    except runtime.CatalogError as error:
        raise ValueError(str(error)) from None
    admin.execute("RESET ROLE")


def key_ids(admin: Any, configuration: dict[str, Any]) -> list[str]:
    admin.execute(
        sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(configuration["ownerRole"]))
    )
    rows = admin.execute(
        sql.SQL("SELECT key_id FROM {}.umf_identity_keys ORDER BY key_id").format(
            sql.Identifier(configuration["schema"])
        )
    ).fetchall()
    admin.execute("RESET ROLE")
    return [row[0] for row in rows]


def remove_key(admin: Any, configuration: dict[str, Any], key_id: str) -> None:
    runtime = _runtime()
    admin.execute(
        sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(configuration["ownerRole"]))
    )
    runtime.remove_identity_key(admin, configuration["schema"], key_id)
    admin.execute("RESET ROLE")


def shown(key_id: str, key: bytes) -> dict[str, str]:
    return {"keyId": key_id, "fingerprint": fingerprint(key)}
