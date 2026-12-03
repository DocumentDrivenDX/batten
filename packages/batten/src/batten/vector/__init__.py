"""Portable `batten.search.vector/1`. Imports no backend."""

from ._client import (
    Authority,
    Backend,
    Collection,
    Limits,
    VectorContext,
    Vectors,
    can_read,
    collection,
    create_vectors,
)
from ._values import (
    CollectionSpec,
    Item,
    Match,
    Scalar,
    VectorError,
    check_vector,
    parse_collections,
)

__all__ = [
    "Authority",
    "Backend",
    "Collection",
    "CollectionSpec",
    "Item",
    "Limits",
    "Match",
    "Scalar",
    "VectorContext",
    "VectorError",
    "Vectors",
    "can_read",
    "check_vector",
    "collection",
    "create_vectors",
    "parse_collections",
]
