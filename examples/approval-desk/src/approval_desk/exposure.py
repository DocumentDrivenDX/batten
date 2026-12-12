"""GraphQL pins for the approval desk. The native digest is an inventory pin, not Weft algebra."""

from __future__ import annotations

import hashlib

from batten.hosting.local import GraphqlExposure, GraphqlOperation

SOURCE_DIGEST = "b" * 64
API_DIGEST = hashlib.sha256(b"batten.approval-desk.graphql/1").hexdigest()
FIELDS = ("id", "owner", "title", "state", "revision", "decided_by")


def graphql_exposure() -> GraphqlExposure:
    reads = (
        GraphqlOperation("approval", "list_requests", "list", False, ("connection",)),
        GraphqlOperation("approval", "get_request", "get", False, ("get_many",)),
    )
    writes = tuple(
        GraphqlOperation("approval", native, host, True)
        for native, host in (
            ("submit_request", "submit"),
            ("edit_request", "edit"),
            ("decide_request", "decide"),
        )
    )
    return GraphqlExposure(
        SOURCE_DIGEST,
        API_DIGEST,
        "approval",
        "Request",
        FIELDS,
        reads + writes,
    )
