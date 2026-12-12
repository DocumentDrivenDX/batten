"""Optional GraphQL exposure pins. The host mounts a route only when these are set."""

from __future__ import annotations

from dataclasses import dataclass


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
    not a Weft or UMF artifact. `api_digest` is the value clients send in
    `x-lintel-api`. Field names are record elements.
    """

    source_digest: str
    api_digest: str
    record_module: str
    record_name: str
    fields: tuple[str, ...]
    operations: tuple[GraphqlOperation, ...]
    key_id: str = "primary"

    def __post_init__(self) -> None:
        if not _digest(self.source_digest) or not _digest(self.api_digest):
            raise ValueError("graphql exposure digests must be sha256 hex")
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


__all__ = ["GraphqlExposure", "GraphqlOperation"]
