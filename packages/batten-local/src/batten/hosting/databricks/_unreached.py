"""A database this host could not use, as exit status 2 and a code. The server's own text can
name a host or a login, so it is never printed."""

from __future__ import annotations

import psycopg
from batten.lakebase import LakebaseError
from batten.postgres import StoreUnavailable
from batten.umf_postgres.hosted import LOGIN_REJECTED, connection_failure

UNREACHED = (LakebaseError, StoreUnavailable, psycopg.OperationalError)
STATUS = 2


def unreached(error: Exception) -> str:
    """Only a missing or rejected login is a refusal; after anything else work may have begun."""
    code = (
        error.code if isinstance(error, StoreUnavailable) else connection_failure(error)
    )
    login = code in {LOGIN_REJECTED, LakebaseError().code}
    return f"{'refused' if login else 'stopped'}: {code}"


__all__ = ["STATUS", "UNREACHED", "unreached"]
