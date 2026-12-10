"""The Lakebase credential: cached, re-minted early, single flight and never leaked."""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from batten.lakebase import LakebaseCredentials, LakebaseError

SECRET = "tok-7f3a91-unique-marker"


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


class Minter:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, endpoint: str) -> str:
        assert endpoint == "projects/p/branches/b/endpoints/e"
        self.calls += 1
        return f"{SECRET}-{self.calls}"


def make(clock: Clock, minter: Minter) -> LakebaseCredentials:
    return LakebaseCredentials(
        "projects/p/branches/b/endpoints/e",
        generate=minter,
        clock=clock,
        ttl_s=2_700,
        margin_s=300,
    )


def test_one_mint_serves_calls_until_the_margin() -> None:
    clock, minter = Clock(), Minter()
    credentials = make(clock, minter)
    first = credentials.password_sync()
    clock.now = 2_399
    assert credentials.password_sync() == first
    assert minter.calls == 1
    clock.now = 2_400
    assert credentials.password_sync() != first
    assert minter.calls == 2


def test_invalidate_forces_a_new_mint() -> None:
    clock, minter = Clock(), Minter()
    credentials = make(clock, minter)
    credentials.password_sync()
    credentials.invalidate()
    credentials.password_sync()
    assert minter.calls == 2


def test_concurrent_callers_share_one_mint() -> None:
    clock, minter = Clock(), Minter()
    credentials = make(clock, minter)
    with ThreadPoolExecutor(32) as pool:
        values = set(pool.map(lambda _: credentials.password_sync(), range(64)))
    assert minter.calls == 1
    assert len(values) == 1


def test_the_async_form_uses_the_same_cache() -> None:
    clock, minter = Clock(), Minter()
    credentials = make(clock, minter)
    assert asyncio.run(credentials.password()) == credentials.password_sync()
    assert minter.calls == 1


def test_a_failed_mint_carries_a_code_and_no_sdk_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(_endpoint: str) -> str:
        raise RuntimeError(f"upstream said {SECRET} for host db.example.net")

    credentials = LakebaseCredentials(
        "projects/p/branches/b/endpoints/e", generate=broken
    )
    with caplog.at_level(logging.DEBUG), pytest.raises(LakebaseError) as caught:
        credentials.password_sync()
    assert caught.value.code == "credential_unavailable"
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert SECRET not in str(caught.value) and "example.net" not in str(caught.value)
    assert SECRET not in caplog.text and "failed" in caplog.text


def test_the_token_never_appears_in_repr_str_or_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    credentials = make(Clock(), Minter())
    with caplog.at_level(logging.DEBUG):
        credentials.password_sync()
    assert SECRET not in repr(credentials) + str(credentials) + caplog.text
    assert "outcome=ok" in caplog.text


def test_an_empty_token_is_a_failure() -> None:
    credentials = LakebaseCredentials(
        "projects/p/branches/b/endpoints/e", generate=lambda _endpoint: ""
    )
    with pytest.raises(LakebaseError):
        credentials.password_sync()
