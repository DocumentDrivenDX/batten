from __future__ import annotations

import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

import psycopg
from batten.lakebase import LakebaseError
from batten.postgres import StoreUnavailable
from batten.umf_postgres.hosted import LOGIN_REJECTED, connection_failure

UNREACHED = (LakebaseError, StoreUnavailable, psycopg.OperationalError)
STATUS = 2
T = TypeVar("T")


def unreached(error: Exception) -> str:
    code = (
        error.code if isinstance(error, StoreUnavailable) else connection_failure(error)
    )
    login = code in {LOGIN_REJECTED, LakebaseError().code}
    return f"{'refused' if login else 'stopped'}: {code}"


def apart(command: Callable[..., T], *given: object) -> T:
    with ThreadPoolExecutor(1) as thread:
        return thread.submit(command, *given).result()


def run_command(
    name: str, command: Callable[[list[str]], int], argv: list[str]
) -> None:
    try:
        code = apart(command, argv)
    except UNREACHED as error:
        print(f"{name} {unreached(error)}", file=sys.stderr)
        code = STATUS
    if code:
        raise SystemExit(code)


__all__ = ["STATUS", "UNREACHED", "apart", "run_command", "unreached"]
