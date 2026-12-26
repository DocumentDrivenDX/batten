from __future__ import annotations

import io
import json
from collections.abc import Callable
from email.message import Message
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError
from urllib.parse import urlsplit

import shapes

if TYPE_CHECKING:
    import requests
    from databricks.sdk import WorkspaceClient

Reply = tuple[int, dict[str, Any]]


def text_of(request: Any) -> str:
    body = request.body
    if isinstance(body, bytes):
        return body.decode()
    assert isinstance(body, str)
    return body


AMBIENT = (
    "DATABRICKS_HOST",
    "DATABRICKS_TOKEN",
    "DATABRICKS_CLIENT_ID",
    "DATABRICKS_CLIENT_SECRET",
    "DATABRICKS_AUTH_TYPE",
    "DATABRICKS_CONFIG_PROFILE",
    "DATABRICKS_CONFIG_FILE",
    "DATABRICKS_METADATA_SERVICE_URL",
    "DATABRICKS_DISCOVERY_URL",
    "DATABRICKS_ACCOUNT_ID",
    "DATABRICKS_WORKSPACE_ID",
)


class Wire:
    def __init__(self) -> None:
        self.routes: dict[
            tuple[str, str], Callable[[requests.PreparedRequest], Reply]
        ] = {}
        self.seen: list[Any] = []

    def serve(
        self,
        shape: shapes.Shape | None,
        *,
        method: str = "",
        path: str = "",
        status: int = 0,
        body: dict[str, Any] | None = None,
    ) -> None:
        use_method = method or (shape.method if shape else "")
        use_path = path or (shape.path if shape else "")
        reply = (
            status or (shape.status if shape else 200),
            body if body is not None else ((shape.body if shape else None) or {}),
        )
        self.routes[(use_method, use_path)] = lambda _request: reply

    def send(
        self, adapter: Any, request: requests.PreparedRequest, **_: Any
    ) -> requests.Response:
        self.seen.append(request)
        parts = urlsplit(request.url or "")
        handler = self.routes.get((request.method or "", parts.path))
        status, body = (
            handler(request)
            if handler
            else (404, {"error_code": "NOT_FOUND", "message": parts.path})
        )
        import requests

        response = requests.Response()
        response.status_code = status
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body).encode()
        response.url = request.url or ""
        response.request = request
        return response

    def open(self, request: Any, timeout: float | None = None) -> io.BytesIO:
        parts = urlsplit(request.full_url)
        handler = self.routes.get((request.get_method(), parts.path))
        status, body = handler(request) if handler else (404, {})
        if status >= 400:
            raise HTTPError(
                request.full_url, status, "refused", Message(), io.BytesIO(b"{}")
            )
        self.seen.append(request)
        return io.BytesIO(json.dumps(body).encode())

    def calls(self, path: str) -> list[Any]:
        return [
            r
            for r in self.seen
            if urlsplit(getattr(r, "url", None) or r.full_url).path == path
        ]


def person(wire: Wire) -> WorkspaceClient:
    wire.serve(shapes.HOST_METADATA)
    return sdk.WorkspaceClient(
        host=shapes.HOST, token=shapes.PERSON_TOKEN, auth_type="pat"
    )


def app(wire: Wire) -> WorkspaceClient:
    wire.serve(shapes.HOST_METADATA)
    wire.serve(shapes.WELL_KNOWN)
    wire.serve(shapes.TOKEN_CLIENT_CREDENTIALS)
    return sdk.WorkspaceClient(
        host=shapes.HOST,
        client_id=shapes.CLIENT_ID,
        client_secret=shapes.CLIENT_SECRET,
        auth_type="oauth-m2m",
    )


class Sdk:
    """The SDK's names, imported on first use so that collecting these tests loads nothing."""

    @property
    def WorkspaceClient(self) -> Any:
        from databricks.sdk import WorkspaceClient

        return WorkspaceClient

    @property
    def Config(self) -> Any:
        from databricks.sdk.config import Config

        return Config

    @property
    def CliTokenSource(self) -> Any:
        from databricks.sdk.credentials_provider import CliTokenSource

        return CliTokenSource

    @property
    def InvalidParameterValue(self) -> Any:
        from databricks.sdk.errors import InvalidParameterValue

        return InvalidParameterValue

    @property
    def PermissionDenied(self) -> Any:
        from databricks.sdk.errors import PermissionDenied

        return PermissionDenied

    @property
    def HostMetadata(self) -> Any:
        from databricks.sdk.oauth import HostMetadata

        return HostMetadata

    @property
    def SessionCredentials(self) -> Any:
        from databricks.sdk.oauth import SessionCredentials

        return SessionCredentials

    @property
    def Token(self) -> Any:
        from databricks.sdk.oauth import Token

        return Token

    @property
    def iam(self) -> Any:
        from databricks.sdk.service import iam

        return iam

    @property
    def jobs(self) -> Any:
        from databricks.sdk.service import jobs

        return jobs

    @property
    def postgres(self) -> Any:
        from databricks.sdk.service import postgres

        return postgres

    @property
    def workspace(self) -> Any:
        from databricks.sdk.service import workspace

        return workspace


sdk = Sdk()
