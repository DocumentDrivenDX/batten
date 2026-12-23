"""A local data directory on UMF's shared profile (SD-035 3.8). The tables name nobody: the
host signs each call with the key in `identity-key`, which only its owner may read, for the
permanent id of whom the gate admitted. A development identity's id is `local:<32 hex>`, minted
the first time the host opens with that identity and kept in `deployment.json`."""

from __future__ import annotations

import json
import os
import secrets
import stat
import tempfile
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from batten.contracts import LOCAL_PERSON
from batten.umf_postgres.signing import SHARED, check_shared, encode
from psycopg import sql

from ._identity_key import FileKeyStore, new_key
from .provision import act_as

HOST_LOGIN = "batten_tables_host"
KEY_FILE = "identity-key"
PERMANENT = "permanentIds"
WIDER = (
    "the identity key file is a link, or may be read or changed by others than its "
    "owner; make it a file readable by its owner only (chmod 600)"
)


def shared_configuration(configuration: dict[str, Any]) -> dict[str, Any]:
    """The application's configuration on the shared profile, with the host's login."""
    check_shared(configuration)
    profile = configuration.get("identityProfile", SHARED)
    if profile != SHARED or "identityBatchLogin" in configuration:
        raise ValueError("a shared local installation takes UMF's shared profile only")
    return {
        **configuration,
        "identityProfile": SHARED,
        "identityHostLogin": configuration.get("identityHostLogin", HOST_LOGIN),
    }


def prepare_login(admin: Any, configuration: dict[str, Any]) -> None:
    """The host's login, which may act as the person and batch roles and nothing else."""
    login = configuration["identityHostLogin"]
    admin.execute(
        sql.SQL(
            "CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
        ).format(sql.Identifier(login))
    )
    act_as(admin, configuration["personRole"], login)
    act_as(admin, configuration["batchRole"], login)


def keyed(data: Path) -> Callable[[Any, dict[str, Any]], None]:
    """Write a new key to the installation's key table, in the install's transaction, and to
    `identity-key`. A refused install removes the data directory, the file with it."""

    def write(admin: Any, metadata: dict[str, Any]) -> None:
        from umf_access.lifecycle.identity_functions import write_identity_key

        configuration = metadata["bundle"]["configuration"]
        key_id, key = new_key()
        admin.execute(
            sql.SQL("SET LOCAL ROLE {}").format(
                sql.Identifier(configuration["ownerRole"])
            )
        )
        write_identity_key(admin, configuration["schema"], key_id, key)
        admin.execute("RESET ROLE")
        metadata[PERMANENT] = {}
        FileKeyStore(data / KEY_FILE).put(encode(key_id, key))

    return write


def read_key(data: Path) -> str:
    """The key's text. Refused when the file is a link, or when anybody but its owner, this
    process's user, may read or change it."""
    path = data / KEY_FILE
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise ValueError(
            "a shared local installation needs its identity key file"
        ) from None
    except OSError:
        raise ValueError(WIDER) from None
    with os.fdopen(handle) as stream:
        found = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(found.st_mode)
            or found.st_uid != os.getuid()
            or found.st_mode & 0o077
        ):
            raise ValueError(WIDER)
        return stream.read()


def minted(
    data: Path, metadata: dict[str, Any], subjects: Collection[str]
) -> dict[str, str]:
    """The permanent id of each development identity in `subjects`, minting those not yet in
    `deployment.json` and writing it whole before they are used."""
    ids: dict[str, str] = dict(metadata.get(PERMANENT, {}))
    missing = sorted(set(subjects) - set(ids))
    if not missing:
        return ids
    for subject in missing:
        ids[subject] = LOCAL_PERSON + secrets.token_hex(16)
    metadata[PERMANENT] = ids
    handle, staged = tempfile.mkstemp(dir=data, prefix=".deployment-")
    try:
        with os.fdopen(handle, "w") as stream:
            json.dump(metadata, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, data / "deployment.json")
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise
    return ids


__all__ = [
    "HOST_LOGIN",
    "KEY_FILE",
    "PERMANENT",
    "keyed",
    "minted",
    "prepare_login",
    "read_key",
    "shared_configuration",
]
