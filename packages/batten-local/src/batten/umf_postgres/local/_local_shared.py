from __future__ import annotations

import json
import os
import secrets
import stat
import tempfile
from collections.abc import Callable, Collection, Mapping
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
    login = configuration["identityHostLogin"]
    admin.execute(
        sql.SQL(
            "CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
        ).format(sql.Identifier(login))
    )
    act_as(admin, configuration["personRole"], login)
    act_as(admin, configuration["batchRole"], login)


def keyed(data: Path) -> Callable[[Any, dict[str, Any]], None]:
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


def stored(data: Path) -> dict[str, str]:
    try:
        found = json.loads((data / "deployment.json").read_text())
    except (OSError, ValueError):
        return {}
    ids = found.get(PERMANENT, {}) if isinstance(found, dict) else {}
    return dict(ids) if isinstance(ids, dict) else {}


def candidates(data: Path, subjects: Collection[str]) -> dict[str, str]:
    held = stored(data)
    return {
        subject: held.get(subject) or LOCAL_PERSON + secrets.token_hex(16)
        for subject in subjects
    }


def minted(
    data: Path,
    metadata: dict[str, Any],
    subjects: Collection[str],
    proposed: Mapping[str, str] | None = None,
) -> dict[str, str]:
    ids: dict[str, str] = dict(metadata.get(PERMANENT, {}))
    missing = sorted(set(subjects) - set(ids))
    if not missing:
        return ids
    for subject in missing:
        ids[subject] = (proposed or {}).get(
            subject
        ) or LOCAL_PERSON + secrets.token_hex(16)
    metadata[PERMANENT] = ids
    _replace(data, "deployment.json", metadata)
    return ids


def _replace(data: Path, name: str, document: Any) -> None:
    handle, staged = tempfile.mkstemp(dir=data, prefix=".deployment-")
    try:
        with os.fdopen(handle, "w") as stream:
            json.dump(document, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, data / name)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise


__all__ = [
    "HOST_LOGIN",
    "KEY_FILE",
    "PERMANENT",
    "candidates",
    "keyed",
    "minted",
    "prepare_login",
    "read_key",
    "shared_configuration",
]
