"""Optional GraphQL exposure pins. The host mounts a route only when these are set."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from difflib import ndiff
from typing import Any


def _digest(value: str) -> bool:
    return len(value) == 64 and all(
        character in "0123456789abcdef" for character in value
    )


@dataclass(frozen=True)
class GraphqlOperation:
    """One host operation published on the GraphQL route."""

    module: str
    operation: str
    host_operation: str
    mutation: bool
    selection_kinds: tuple[str, ...] = ()


@dataclass(frozen=True)
class GraphqlExposure:
    """Artifact pins and the operations a host may serve at its GraphQL route.

    `source_digest` is the SHA-256 of the published operation inventory. It is
    not a Weft or UMF artifact. `schema` is the bytes of the GraphQL schema file.
    The host refuses to start unless it is exactly what the resolvers serve.
    Field names are record elements.
    """

    source_digest: str
    schema: bytes
    record_module: str
    record_name: str
    fields: tuple[str, ...]
    operations: tuple[GraphqlOperation, ...]
    key_id: str = "primary"

    def __post_init__(self) -> None:
        if not _digest(self.source_digest):
            raise ValueError("graphql exposure source digest must be sha256 hex")
        if not isinstance(self.schema, bytes):
            raise ValueError("graphql exposure schema must be the schema file's bytes")
        if (
            not self.record_module
            or not self.record_name
            or not self.key_id
            or not self.fields
            or not self.operations
        ):
            raise ValueError("graphql exposure requires a record and operations")
        if len(set(self.fields)) != len(self.fields):
            raise ValueError("graphql exposure fields must be unique")
        hosts = [item.host_operation for item in self.operations]
        if len(set(hosts)) != len(hosts):
            raise ValueError("graphql exposure operations must be unique")

    @property
    def api_digest(self) -> str:
        """SHA-256 of the schema bytes: the value clients send in `x-lintel-api`."""
        return hashlib.sha256(self.schema).hexdigest()


# What the resolvers take and return. `Request` comes from the exposure's fields.
_SERVED = """
type Query {
  request(id: ID!): Request
  requests(first: Int!, after: String): RequestConnection!
}
type RequestConnection { edges: [RequestEdge!]! pageInfo: PageInfo! }
type RequestEdge { node: Request! }
type PageInfo { hasNextPage: Boolean! endCursor: String }
type Mutation {
  submitRequest(title: String!, invocationKey: String!): CommandResult!
  editRequest(id: ID!, title: String!, revision: String!, invocationKey: String!): CommandResult!
  decideRequest(id: ID!, revision: String!, decision: String!, invocationKey: String!): CommandResult!
}
type CommandResult { status: String! invocationKey: String! durability: String! }
type Request {
"""


def _field_name(element: str) -> str:
    return "decidedBy" if element == "decided_by" else element


def _canonical(graphql: Any, text: str) -> tuple[Any, object, list[str]]:
    """The schema, all it declares but descriptions, and that as sorted lines."""
    schema = graphql.build_schema(text)
    graphql.assert_valid_schema(schema)
    facts = graphql.introspection_from_schema(
        graphql.lexicographic_sort_schema(schema),
        descriptions=False,
        schema_description=False,
    )
    for directive in facts["__schema"]["directives"]:
        directive["locations"].sort()
    client = graphql.build_client_schema(facts)
    # print_schema leaves out built-in directives.
    lines = [
        graphql.print_directive(item)
        for item in client.directives
        if graphql.is_specified_directive(item)
    ]
    owner = ""
    for line in graphql.print_schema(client).splitlines():
        owner = owner if line.startswith(" ") else line
        if line.strip("}"):
            lines.append(line if line == owner else f"{owner} {line.strip()}")
    return schema, facts, lines


def _checked_schema(graphql: Any, exposure: GraphqlExposure) -> Any:
    """Build the schema, or refuse if it is not exactly what the resolvers serve."""
    record = (
        f"{_field_name(name)}: {'ID' if name == 'id' else 'String'}!"
        for name in exposure.fields
    )
    _, served, wants = _canonical(graphql, _SERVED + " ".join(record) + "}")
    try:
        schema, facts, has = _canonical(graphql, exposure.schema.decode())
    except (UnicodeDecodeError, TypeError, graphql.GraphQLError) as error:
        raise ValueError(f"graphql schema is not valid: {error}") from error
    if facts != served:
        detail = "; ".join(line for line in ndiff(wants, has) if line[0] in "-+")
        raise ValueError(f"graphql schema differs (- missing, + not served): {detail}")
    return schema


__all__ = ["GraphqlExposure", "GraphqlOperation"]
