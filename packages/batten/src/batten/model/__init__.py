"""Portable `batten.model/1`. Names an alias and a budget, never a vendor."""

from ._client import (
    Alias,
    AliasBinding,
    Authority,
    Backend,
    ModelContext,
    Models,
    alias,
    create_models,
    settle_spend,
)
from ._schema import supported as schema_supported
from ._schema import valid as schema_valid
from ._spend import Budget, Spend, SpendStore
from ._values import (
    DEFAULT_OUTPUT_TOKENS,
    AliasSpec,
    Completion,
    Message,
    ModelError,
    Reply,
    Request,
    Usage,
    parse_aliases,
)

__all__ = [
    "DEFAULT_OUTPUT_TOKENS",
    "Alias",
    "AliasBinding",
    "AliasSpec",
    "Authority",
    "Backend",
    "Budget",
    "Completion",
    "Message",
    "ModelContext",
    "ModelError",
    "Models",
    "Reply",
    "Request",
    "Spend",
    "SpendStore",
    "Usage",
    "alias",
    "create_models",
    "parse_aliases",
    "schema_supported",
    "schema_valid",
    "settle_spend",
]
