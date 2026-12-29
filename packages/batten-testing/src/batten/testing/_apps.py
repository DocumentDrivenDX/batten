from __future__ import annotations

from typing import Any

from ._routes import Reply, Request, Route

PREFIX = "/api/2.0/apps/"


def app_body(name: str, url: str, creator: str) -> dict[str, Any]:
    """The `App` that `GET /api/2.0/apps/{name}` answers, with the fields Batten reads."""
    return {
        "name": name,
        "url": url,
        "creator": creator,
        "app_status": {"state": "RUNNING"},
    }


def get(request: Request) -> Reply:
    name = request.path.removeprefix(PREFIX)
    with request.state.lock:
        found = request.state.apps.get(name)
    if found is None:
        return 404, {
            "error_code": "RESOURCE_DOES_NOT_EXIST",
            "message": f"App {name} not found",
        }
    return 200, app_body(name, *found)


ROUTES = (Route("GET", PREFIX + "*", get, "apps.get"),)
