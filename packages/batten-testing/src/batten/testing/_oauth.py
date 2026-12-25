from __future__ import annotations

import base64
import binascii
from typing import Any
from urllib.parse import parse_qs

from ._routes import Reply, Request, Route

HOST_METADATA = "/.well-known/databricks-config"
DISCOVERY = "/oidc/.well-known/oauth-authorization-server"
TOKEN = "/oidc/v1/token"


def host_metadata(request: Request) -> Reply:
    return 200, {"oidc_endpoint": f"{request.url}/oidc"}


def discovery(request: Request) -> Reply:
    url = request.url
    found: dict[str, Any] = {
        "issuer": f"{url}/oidc",
        "authorization_endpoint": f"{url}/oidc/v1/authorize",
        "token_endpoint": f"{url}{TOKEN}",
        "grant_types_supported": ["client_credentials"],
    }
    return 200, found


def _client(authorization: str, form: dict[str, list[str]]) -> tuple[str, str]:
    scheme, _, given = authorization.partition(" ")
    if scheme == "Basic":
        try:
            name, _, secret = base64.b64decode(given).decode().partition(":")
        except (binascii.Error, UnicodeDecodeError):
            return "", ""
        return name, secret
    return form.get("client_id", [""])[0], form.get("client_secret", [""])[0]


def token(request: Request) -> Reply:
    """The machine-to-machine route: a client id and secret for a token that lasts as long
    as the principal's lifetime says."""
    form = parse_qs(request.body.decode(errors="replace"))
    if form.get("grant_type") != ["client_credentials"]:
        return 400, {"error": "unsupported_grant_type"}
    issued = request.state.sign_in(*_client(request.authorization, form))
    if issued is None:
        return 401, {"error": "invalid_client", "error_description": "invalid client"}
    access, lifetime = issued
    return 200, {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": int(lifetime),
        "scope": "all-apis",
    }


ROUTES = (
    Route("GET", HOST_METADATA, host_metadata, "oauth.host-metadata", bearer=False),
    Route("GET", DISCOVERY, discovery, "oauth.well-known", bearer=False),
    Route("POST", TOKEN, token, "oauth.token", bearer=False),
)
