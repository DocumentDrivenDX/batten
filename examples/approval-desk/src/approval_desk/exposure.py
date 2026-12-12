"""GraphQL pins for the approval desk. The source digest hashes this inventory."""

from __future__ import annotations

import hashlib
import json
from importlib.resources import files

from batten.hosting.local import GraphqlExposure, GraphqlOperation

SCHEMA = files("approval_desk").joinpath("schema.graphql").read_bytes()
API_DIGEST = hashlib.sha256(SCHEMA).hexdigest()
FIELDS = ("id", "owner", "title", "state", "revision", "decided_by")
OPERATIONS = (
    ("approval", "list_requests", "list", False, ("connection",)),
    ("approval", "get_request", "get", False, ("get_many",)),
    ("approval", "submit_request", "submit", True, ()),
    ("approval", "edit_request", "edit", True, ()),
    ("approval", "decide_request", "decide", True, ()),
)


def source_digest() -> str:
    """SHA-256 of the operations this route publishes. Not a Weft or UMF artifact."""
    body = {
        "fields": FIELDS,
        "operations": OPERATIONS,
        "record": ("approval", "Request"),
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def graphql_exposure() -> GraphqlExposure:
    operations = tuple(
        GraphqlOperation(module, native, host, mutation, kinds)
        for module, native, host, mutation, kinds in OPERATIONS
    )
    return GraphqlExposure(
        source_digest(),
        SCHEMA,
        "approval",
        "Request",
        FIELDS,
        operations,
    )
