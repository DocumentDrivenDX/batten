from __future__ import annotations

from . import _oauth, _scim
from ._routes import Route

ROUTES: tuple[Route, ...] = (*_oauth.ROUTES, *_scim.ROUTES)
INDEX = {(route.method, route.path): route for route in ROUTES}
