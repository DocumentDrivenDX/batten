"""A Starlette route that matches one path exactly, without Mount's slash redirect."""

from __future__ import annotations

from starlette.routing import BaseRoute, Match
from starlette.types import ASGIApp, Receive, Scope, Send


def route_path(scope: Scope) -> str:
    """Return the path below root_path, stripping only at a path boundary."""
    path = str(scope.get("path", ""))
    root_path = str(scope.get("root_path", ""))
    if not root_path:
        return path
    if path == root_path:
        return ""
    if path.startswith(root_path) and path[len(root_path)] == "/":
        return path[len(root_path) :]
    return path


class _ExactRoute(BaseRoute):
    """Match one path; Starlette redirects its trailing-slash variant to this path."""

    def __init__(self, path: str, app: ASGIApp) -> None:
        self.path = path
        self.app = app

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] != "http" or route_path(scope) != self.path:
            return Match.NONE, {}
        root_path = scope.get("root_path", "")
        child_scope = {
            "path_params": dict(scope.get("path_params", {})),
            "app_root_path": scope.get("app_root_path", root_path),
            "root_path": root_path + self.path,
            "endpoint": self.app,
        }
        return Match.FULL, child_scope

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)
