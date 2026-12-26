from __future__ import annotations

from typing import Any

from ._routes import Reply, Request, Route
from ._state import Me

ME = "/api/2.0/preview/scim/v2/Me"
USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"


def me_body(found: Me) -> dict[str, Any]:
    """The SCIM `User` that `GET /api/2.0/preview/scim/v2/Me` answers, with the fields the
    SDK's `User.from_dict` reads. A service principal's `userName` is its application id."""
    return {
        "schemas": [USER_SCHEMA],
        "id": found.id,
        "userName": found.user,
        "active": True,
        "displayName": found.user,
        "groups": [
            {
                "display": display,
                "type": "direct",
                "value": group,
                "$ref": f"Groups/{group}",
            }
            for group, display in found.groups.items()
        ],
    }


def me(request: Request) -> Reply:
    assert request.who is not None
    return 200, me_body(request.who)


ROUTES = (Route("GET", ME, me, "scim.me"),)
