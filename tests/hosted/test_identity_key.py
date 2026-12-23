"""The signing key's text, fingerprint and the host's two secret stores (SD-035 3.2). No
database and no workspace: the Databricks client is a fake. All keys are fabricated."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

import pytest
from batten.hosting.databricks._data_commands import key_store
from batten.umf_postgres.local._identity_key import (
    STORE_FAILED,
    DatabricksKeyStore,
    FileKeyStore,
    decode,
    encode,
    fingerprint,
    new_key,
)

KEY = bytes(range(32))


def test_the_secret_holds_the_key_id_and_key_and_nothing_else() -> None:
    key_id, key = new_key()
    assert decode(encode(key_id, key)) == (key_id, key)
    assert decode(encode("k1", KEY) + "\n") == ("k1", KEY)
    for bad in ("k1", "k1." + "A" * 42, "K1." + "A" * 43, "k1." + "A" * 43 + "x"):
        with pytest.raises(ValueError, match="malformed identity key secret") as caught:
            decode(bad)
        assert bad not in str(caught.value)
    with pytest.raises(ValueError, match="malformed"):
        encode("k1", KEY[:31])


def test_the_fingerprint_is_labelled_and_names_one_key() -> None:
    assert fingerprint(KEY) == fingerprint(bytes(KEY))
    assert fingerprint(KEY) != fingerprint(bytes(range(1, 33)))
    assert KEY.hex() not in fingerprint(KEY)
    assert len(fingerprint(KEY)) == 64


def test_the_file_store_is_its_owners_only_and_replaced_whole(tmp_path: Path) -> None:
    path = tmp_path / "identity-key"
    store = FileKeyStore(path)
    store.put(encode("k1", KEY))
    store.put(encode("k2", KEY))
    assert decode(path.read_text()) == ("k2", KEY)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["identity-key"]
    store.discard()
    store.discard()
    assert not path.exists()
    with pytest.raises(ValueError, match="the directory does not exist"):
        FileKeyStore(tmp_path / "absent" / "identity-key").put(encode("k1", KEY))


class Secrets:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, ...]] = []

    def put_secret(self, scope: str, key: str, *, string_value: str) -> None:
        self.calls.append(("put", scope, key, string_value))
        if self.fail:
            raise RuntimeError("https://workspace.example.org refused scope app-scope")

    def delete_secret(self, scope: str, key: str) -> None:
        self.calls.append(("delete", scope, key))
        if self.fail:
            raise RuntimeError("https://workspace.example.org refused scope app-scope")


def test_the_databricks_store_writes_one_secret_and_reports_codes_only() -> None:
    secrets = Secrets()
    store = DatabricksKeyStore("app-scope/identity-key", lambda: secrets)
    store.put("k1.value")
    store.discard()
    assert secrets.calls == [
        ("put", "app-scope", "identity-key", "k1.value"),
        ("delete", "app-scope", "identity-key"),
    ]
    failing: Any = Secrets(fail=True)
    for call in (
        lambda: DatabricksKeyStore("app-scope/k", lambda: failing).put("k1.value"),
        lambda: DatabricksKeyStore("app-scope/k", lambda: failing).discard(),
    ):
        with pytest.raises(ValueError) as caught:
            call()
        assert str(caught.value) == STORE_FAILED
        assert caught.value.__cause__ is None
    for target in ("app-scope", "app scope/key", "/key", "scope/"):
        with pytest.raises(ValueError, match="expected SCOPE/KEY"):
            DatabricksKeyStore(target, lambda: secrets)


def test_one_store_is_named_at_most(tmp_path: Path) -> None:
    assert key_store(None, None) is None
    assert isinstance(key_store(tmp_path / "k", None), FileKeyStore)
    assert isinstance(key_store(None, "scope/key"), DatabricksKeyStore)
    with pytest.raises(ValueError, match="name one identity key store"):
        key_store(tmp_path / "k", "scope/key")
