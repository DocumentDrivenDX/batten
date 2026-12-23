from __future__ import annotations

from batten.storage import StorageError

from ._api import FilesResponse

CODES = {
    401: "denied",
    403: "denied",
    409: "path_conflict",
    412: "precondition_failed",
    413: "limit_exceeded",
    416: "range_not_satisfiable",
    408: "unavailable",
    429: "unavailable",
    503: "unavailable",
}


def refusal(status: int, *, matches: bool = False) -> StorageError:
    if status == 404:
        return StorageError("precondition_failed" if matches else "not_found")
    return StorageError(CODES.get(status, "io_failure"))


def drain(response: FilesResponse) -> None:
    try:
        response.close()
    except OSError:
        pass


def etag(response: FilesResponse) -> str:
    value = response.headers.get("etag")
    if not value:
        raise StorageError("io_failure")
    return value
