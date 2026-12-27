from __future__ import annotations

from batten.permissions import fold_principal, principal_problem


def check_authors(value: object) -> tuple[str, ...]:
    """The environment document's authors: a list of principals, `user:<address>`, each
    once (compared without letter case). An empty list is allowed: the stop on an author
    approving their own release is then off for the deployment."""
    if not isinstance(value, list):
        raise ValueError("the environment's authors must be a list of principals")
    for entry in value:
        problem = (
            "is not text" if not isinstance(entry, str) else principal_problem(entry)
        )
        if problem is not None:
            raise ValueError(
                f"the author entry {entry!r} {problem};"
                " write each author as user:<address>"
            )
    if len({fold_principal(entry) for entry in value}) != len(value):
        raise ValueError("an author is listed twice")
    return tuple(value)
