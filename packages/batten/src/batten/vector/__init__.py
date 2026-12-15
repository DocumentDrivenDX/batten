"""Portable `batten.search.vector/1`. Imports no backend."""

from ._client import (
    Authority,
    Backend,
    Collection,
    KeywordBackend,
    Limits,
    VectorContext,
    Vectors,
    can_read,
    collection,
    create_vectors,
)
from ._extract import (
    ExtractLimits,
    Extractor,
    Locator,
    Passage,
    PlainText,
    extract_passages,
)
from ._values import (
    CollectionSpec,
    Item,
    Match,
    Scalar,
    VectorError,
    check_vector,
    parse_collections,
    words,
)

__all__ = [
    "Authority",
    "Backend",
    "Collection",
    "CollectionSpec",
    "ExtractLimits",
    "Extractor",
    "Item",
    "KeywordBackend",
    "Limits",
    "Locator",
    "Match",
    "Passage",
    "PlainText",
    "Scalar",
    "VectorContext",
    "VectorError",
    "Vectors",
    "can_read",
    "check_vector",
    "collection",
    "create_vectors",
    "extract_passages",
    "parse_collections",
    "words",
]
