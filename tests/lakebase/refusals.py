"""What a host or command says when it cannot log in, and what it must never say."""

from __future__ import annotations

from types import SimpleNamespace

from batten.hosting.databricks._stores_binding import StoresPlan
from lakebase_fake import APP, LakebaseFake

WRONG = " password=fabricated-wrong"
REJECTED = "refused: database_login_rejected\n"
STORES = StoresPlan("batten_store", ("permissions",), agent_schema="batten_agent")
ARTIFACT = SimpleNamespace(id="example.app")


def said_nothing_native(fake: LakebaseFake, shown: str, user: str = APP) -> None:
    for text in (f"host={fake.host}", "127.0.0.1", user, "authentication", "FATAL"):
        assert text not in shown
    assert "connection to server" not in shown and "fabricated-wrong" not in shown
