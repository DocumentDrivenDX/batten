"""The Lakebase endpoint the operator approved, checked against the process environment."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class LakebasePin:
    """What the digest-pinned host document names: refused unless the environment agrees."""

    host: str
    database: str
    endpoint: str  # projects/<p>/branches/<b>/endpoints/<e>

    def __post_init__(self) -> None:
        if not (self.host and self.database and self.endpoint):
            raise ValueError("Lakebase pin needs host, database and endpoint")


@dataclass(frozen=True)
class LakebaseEndpoint:
    host: str
    port: int
    database: str
    user: str
    endpoint: str

    @classmethod
    def from_environment(
        cls, env: Mapping[str, str], *, pinned: LakebasePin
    ) -> LakebaseEndpoint:
        """Refusals name the variable, never its value. A password or a DSN beside the
        endpoint is two sources of truth, so it is refused too."""
        for name in ("PGPASSWORD", "BATTEN_DATABASE_URL"):
            if env.get(name):
                raise ValueError(f"{name} must not be set with a Lakebase endpoint")
        for name, expected in (
            ("PGHOST", pinned.host),
            ("PGDATABASE", pinned.database),
            ("ENDPOINT_NAME", pinned.endpoint),
        ):
            if env.get(name) != expected:
                raise ValueError(f"{name} differs from the approved Lakebase binding")
        try:
            port = int(env.get("PGPORT", "5432"))
        except ValueError:
            raise ValueError("PGPORT must be an integer") from None
        user = env.get("PGUSER", "")
        if not user or user != env.get("DATABRICKS_CLIENT_ID"):
            raise ValueError("PGUSER differs from DATABRICKS_CLIENT_ID")
        return cls(pinned.host, port, pinned.database, user, pinned.endpoint)
