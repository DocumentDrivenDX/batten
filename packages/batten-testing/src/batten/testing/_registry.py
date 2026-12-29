from __future__ import annotations

from . import _apps, _oauth, _scim
from ._routes import Route

ROUTES: tuple[Route, ...] = (*_oauth.ROUTES, *_scim.ROUTES, *_apps.ROUTES)
INDEX = {(route.method, route.path): route for route in ROUTES}


def find(method: str, path: str) -> Route | None:
    """The route for `path`; a route whose path ends in `*` answers every path under it."""
    exact = INDEX.get((method, path))
    if exact is not None:
        return exact
    for route in ROUTES:
        if (
            route.method == method
            and route.path.endswith("*")
            and path.startswith(route.path[:-1])
            and len(path) > len(route.path) - 1
        ):
            return route
    return None
