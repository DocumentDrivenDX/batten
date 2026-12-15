"""A Databricks model serving endpoint as a model alias (CONTRACT-024), for agents and for
`Alias.complete`.

The wire client is Tether's own, over the workspace's OpenAI-compatible route. It connects only
to the workspace host the operator names here."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal

from batten.model import AliasBinding, Budget

if TYPE_CHECKING:
    from tether.client import ModelExecutionLimits

HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
ENDPOINT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
Authorization = Callable[[], Awaitable[str | None]]


class ApplicationCredential:
    """The App's own identity, from the workspace SDK, which renews its token itself."""

    def __init__(self, authorization: Authorization | None = None) -> None:
        self._given = authorization
        self._headers: Callable[[], dict[str, str]] | None = None

    async def authorization(self) -> str | None:
        if self._given is not None:
            return await self._given()
        return await asyncio.to_thread(self._from_workspace)

    def _from_workspace(self) -> str | None:
        if self._headers is None:
            from databricks.sdk import WorkspaceClient

            self._headers = WorkspaceClient().config.authenticate
        return self._headers().get("Authorization")

    def __repr__(self) -> str:
        return "ApplicationCredential()"


def serving_alias(
    endpoint: str,
    budget: Budget,
    limits: ModelExecutionLimits,
    *,
    workspace: str,
    identity: Literal["application", "caller"],
    authorization: Authorization | None = None,
    transport: Any = None,
) -> AliasBinding:
    """The alias binding for one serving endpoint of `workspace` (its bare host name).

    `caller` sends the signed-in person's own token and never anything else: with no live token
    the call is refused. `application` sends the App's identity; `authorization` replaces the
    SDK's header value for it, and `transport` the HTTP transport (tests). The request tags
    name the person and the session, so the workspace's own usage records can."""
    try:
        from batten.tether import TetherBackend
        from tether.adapters.openai_compat import OpenAICompatModel
    except ImportError:
        raise ValueError("a serving endpoint alias needs the serving extra") from None
    if HOST.fullmatch(workspace) is None:
        raise ValueError("expected the workspace's bare host name")
    if ENDPOINT.fullmatch(endpoint) is None:
        raise ValueError("invalid serving endpoint name")
    port = OpenAICompatModel(
        base_url=f"https://{workspace}/serving-endpoints",
        tiers={endpoint: endpoint},
        limits=limits,
        output_limit_field="max_tokens",
        # Claude endpoints answer 400 to a request with tools that has `parallel_tool_calls`.
        supports_parallel_tool_calls=False,
        application_credential=ApplicationCredential(authorization)
        if identity == "application"
        else None,
        request_tags_header="Databricks-Ai-Gateway-Request-Tags",
        stream_profile="databricks-ai-gateway-stream-v1",
        transport=transport,
    )
    return AliasBinding(endpoint, TetherBackend(port), budget, identity)


__all__ = ["serving_alias"]
