"""The Files API transport and the operator's `volumesBinding`, for the deployed host.

No SDK is imported. The Databricks SDK's raw request path hides the response status, which
a Range, a conditional write and a 412 all depend on, and it retries a seekable PUT body; so
this is plain `http.client`, one connection per request, no redirects, no retries, with the
`Authorization` header supplied by the caller: `databricks.sdk.Config().authenticate` for the
app's own service principal, or the signed-in person's forwarded token."""

from __future__ import annotations

import http.client
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from urllib.parse import urlencode, urlsplit

from batten.contracts import Actor
from batten.databricks.volumes import (
    AppSource,
    FilesApi,
    FilesBounds,
    FilesSource,
    PersonSource,
    VolumeJournal,
    VolumesProvider,
    create_provider,
)
from batten.governed import Credentials
from batten.storage import Limits, StorageError

AUTHORITIES = ("person", "app")
_BINDING = frozenset({
    "provider",
    "resource",
    "workspace_ref",
    "volume_root",
    "authority_ref",
    "files_api",
    "limits",
})
_REQUIRED = frozenset({
    "provider",
    "resource",
    "workspace_ref",
    "volume_root",
    "limits",
})
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


class _Response:
    def __init__(
        self, connection: http.client.HTTPConnection, response: http.client.HTTPResponse
    ) -> None:
        self._connection, self._response = connection, response
        self.status = response.status
        self.headers = {k.lower(): v for k, v in response.getheaders()}

    def read(self, size: int = -1) -> bytes:
        try:
            return self._response.read(None if size < 0 else size)
        except http.client.HTTPException as error:
            raise ConnectionError("response broken") from error

    def close(self) -> None:
        self._response.close()
        self._connection.close()


class HttpFilesApi:
    """One blocking request at a time, safe to call from worker threads."""

    def __init__(
        self,
        base_url: str,
        authenticate: Callable[[], Mapping[str, str]],
        bounds: FilesBounds,
        *,
        loopback_http: bool = False,
    ) -> None:
        url = urlsplit(base_url)
        secure = url.scheme == "https" and bool(url.hostname)
        local = loopback_http and url.scheme == "http" and url.hostname in _LOOPBACK
        if not (secure or local) or url.path not in {"", "/"} or url.username:
            raise ValueError("expected a bare https origin for the Files API")
        self._origin, self._authenticate, self._bounds = url, authenticate, bounds

    @property
    def bounds(self) -> FilesBounds:
        return self._bounds

    @property
    def origin(self) -> str:
        return self._origin.geturl()

    def derive(
        self,
        *,
        authenticate: Callable[[], Mapping[str, str]] | None = None,
        bounds: FilesBounds | None = None,
    ) -> HttpFilesApi:
        """The same origin with another credential or API version (probes use this)."""
        derived = object.__new__(HttpFilesApi)
        derived._origin = self._origin
        derived._authenticate = authenticate or self._authenticate
        derived._bounds = bounds or self._bounds
        return derived

    def _connect(self, timeout: float) -> http.client.HTTPConnection:
        url = self._origin
        host = url.hostname or ""
        if url.scheme == "https":
            return http.client.HTTPSConnection(
                host,
                url.port,
                timeout=timeout,
                context=ssl.create_default_context(),
            )
        return http.client.HTTPConnection(host, url.port, timeout=timeout)

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float,
    ) -> _Response:
        target = f"/api/{self._bounds.api}/fs/{path}"
        if query:
            target += "?" + urlencode(query)
        sent = {**(headers or {}), **self._authenticate()}
        connection = self._connect(timeout)
        try:
            connection.request(method, target, body=body, headers=sent)
            return _Response(connection, connection.getresponse())
        except http.client.HTTPException as error:
            connection.close()
            raise ConnectionError("request failed") from error
        except BaseException:
            connection.close()
            raise


@dataclass(frozen=True)
class FilesHost:
    """What the host knows about the workspace: where the Files API is, and how the app
    itself signs in. `workspace_ref: default` is the workspace the app runs in."""

    base_url: str
    app_authenticate: Callable[[], Mapping[str, str]] | None = None
    bounds: FilesBounds = FilesBounds()
    loopback_http: bool = False


def _source(
    authority: str, host: FilesHost, credentials: Credentials | None
) -> FilesSource:
    if authority == "app":
        if host.app_authenticate is None:
            raise ValueError("the app's own credential is not configured")
        api = HttpFilesApi(
            host.base_url,
            host.app_authenticate,
            host.bounds,
            loopback_http=host.loopback_http,
        )
        return AppSource(api)
    if credentials is None:
        raise ValueError("the person's forwarded credential is not configured")

    async def api_for(subject: str) -> FilesApi | None:
        token = await credentials.credential(Actor(subject))
        if token is None:
            return None
        return HttpFilesApi(
            host.base_url,
            lambda: {"Authorization": f"Bearer {token}"},
            host.bounds,
            loopback_http=host.loopback_http,
        )

    return PersonSource(host.bounds, api_for)


def volumes_provider(
    binding: Mapping[str, object],
    host: FilesHost,
    credentials: Credentials | None,
) -> VolumesProvider:
    """A `volumesBinding` as a provider. Refuses anything it does not recognize.

    The signed-in person's own token is the default credential (`authority_ref` absent means
    `person`); the app's service principal is an explicit opt-in (`"app"`). A background job or
    any caller that is not a signed-in person is refused under `person`."""
    keys = set(binding)
    if (
        not _REQUIRED <= keys <= _BINDING
        or binding["provider"] != "batten.databricks.volumes"
    ):
        raise ValueError("invalid volumes binding")
    authority = binding.get("authority_ref", "person")
    if authority not in AUTHORITIES or binding["workspace_ref"] != "default":
        raise ValueError("invalid volumes binding")
    if binding.get("files_api", host.bounds.api) != host.bounds.api:
        raise ValueError("Files API version differs from the host's")
    limits, root = binding["limits"], binding["volume_root"]
    if not isinstance(limits, Mapping) or not isinstance(root, str):
        raise ValueError("invalid volumes binding")
    source = _source(str(authority), host, credentials)
    try:
        return create_provider(
            source, root, _limits(limits), journal=VolumeJournal(root)
        )
    except StorageError:
        raise ValueError("invalid volumes binding") from None


def _limits(values: Mapping[str, object]) -> Limits:
    names = [f.name for f in fields(Limits)]
    ints = {k: v for k, v in values.items() if type(v) is int}
    if set(values) != set(names) or len(ints) != len(names):
        raise ValueError("invalid volumes binding limits")
    try:
        return Limits(*(ints[n] for n in names))
    except ValueError:
        raise ValueError("invalid volumes binding limits") from None


__all__ = ["FilesHost", "HttpFilesApi", "volumes_provider"]
