"""Optional GraphQL exposure pins. The host mounts a route only when these are set."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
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
    The host refuses to start unless it declares what the resolvers serve.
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


def _shape(graphql: Any, kind: Any) -> dict[str, str]:
    """Each field of an object type as `name(argument: Type): Type`, arguments sorted."""
    shapes: dict[str, str] = {}
    for name, field in kind.fields.items() if graphql.is_object_type(kind) else ():
        arguments = ", ".join(
            f"{key}: {item.type}{' = default' if item.ast_node.default_value else ''}"
            for key, item in sorted(field.args.items())
        )
        arguments = f"({arguments})" if arguments else ""
        shapes[name] = f"{name}{arguments}: {field.type}"
    return shapes


def _checked_schema(graphql: Any, exposure: GraphqlExposure) -> Any:
    """Build the schema, or refuse with every difference from what the resolvers serve."""
    try:
        schema = graphql.build_schema(exposure.schema.decode())
        graphql.assert_valid_schema(schema)
    except (UnicodeDecodeError, TypeError, graphql.GraphQLError) as error:
        raise ValueError(f"graphql schema is not valid: {error}") from error
    record = (
        f"{_field_name(name)}: {'ID' if name == 'id' else 'String'}!"
        for name in exposure.fields
    )
    served = graphql.build_schema(_SERVED + " ".join(record) + "}")
    roots = {"Query": schema.query_type, "Mutation": schema.mutation_type}
    problems: list[str] = []
    for owner, kind in served.type_map.items():
        if owner.startswith("__"):
            continue
        wants = _shape(graphql, kind)
        has = _shape(graphql, roots.get(owner, schema.type_map.get(owner)))
        for name in {**wants, **has}:
            if name not in has:
                problems.append(f"{owner}.{wants[name]} is missing")
            elif name not in wants:
                problems.append(f"{owner}.{has[name]} is not served")
            elif has[name] != wants[name]:
                problems.append(f"{owner}.{has[name]} should be {wants[name]}")
    if problems:
        raise ValueError("graphql schema differs: " + "; ".join(problems))
    return schema


__all__ = ["GraphqlExposure", "GraphqlOperation"]
