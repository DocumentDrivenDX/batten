"""Common authority boundary for D1 application records."""

from batten.contracts import ExecutionScope


def permits_scope(scope: ExecutionScope | None, source_digest: str) -> bool:
    return (
        scope is not None
        and scope.application.digest == source_digest
        and scope.principal.kind == "person"
        and bool(scope.principal.subject)
        and scope.principal.delegation is None
    )
