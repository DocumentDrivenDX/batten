"""A capability call is recorded before it happens, or it does not happen (CONTRACT-001)."""

from __future__ import annotations

import asyncio

import pytest
from batten.contracts import recorded

pytestmark = pytest.mark.asyncio


class Refused(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


class Authority:
    """Records what it is told; `lose` names the outcomes it fails to record."""

    def __init__(self, *lose: str, allowed: bool = True) -> None:
        self.seen: list[str] = []
        self.lose, self.allowed = lose, allowed

    async def check(self, operation: str) -> None:
        if not self.allowed:
            raise Refused("permission_denied", operation)

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        if outcome in self.lose or "*" in self.lose:
            raise RuntimeError("capture is down")
        self.seen.append(outcome)


class Provider:
    def __init__(self, error: BaseException | None = None) -> None:
        self.calls, self.error = 0, error

    async def __call__(self) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return "answer"


async def run(authority: Authority, provider: Provider, mutation: bool = True) -> str:
    return await recorded(authority, "thing:change", mutation, provider, Refused)


async def test_the_start_is_recorded_before_the_provider_is_called() -> None:
    authority, provider = Authority(), Provider()

    async def looking() -> str:
        assert authority.seen == ["started"]
        return await provider()

    assert await recorded(authority, "a", True, looking, Refused) == "answer"
    assert authority.seen == ["started", "ok"]


@pytest.mark.parametrize("mutation", [True, False])
async def test_without_a_start_record_the_provider_is_not_called(
    mutation: bool,
) -> None:
    provider = Provider()
    with pytest.raises(Refused) as refused:
        await run(Authority("*"), provider, mutation)
    assert refused.value.code == "audit_unavailable"
    assert provider.calls == 0


@pytest.mark.parametrize(
    ("mutation", "code"), [(True, "uncertain"), (False, "audit_unavailable")]
)
@pytest.mark.parametrize("error", [None, Refused("rate_limited")])
async def test_an_unrecorded_ending_gives_no_result(
    mutation: bool, code: str, error: Exception | None
) -> None:
    provider = Provider(error)
    with pytest.raises(Refused) as refused:
        await run(Authority("ok", "rate_limited"), provider, mutation)
    assert refused.value.code == code and provider.calls == 1


async def test_a_refused_call_stays_refused_when_that_cannot_be_recorded() -> None:
    provider = Provider()
    with pytest.raises(Refused) as refused:
        await run(Authority("*", allowed=False), provider)
    assert refused.value.code == "permission_denied" and provider.calls == 0


async def test_errors_are_recorded_by_code_and_never_by_text() -> None:
    for error, outcome in (
        (Refused("rate_limited"), "rate_limited"),
        (ValueError("fabricated secret text"), "failed"),
    ):
        authority = Authority()
        with pytest.raises(type(error)):
            await run(authority, Provider(error))
        assert authority.seen == ["started", outcome]


@pytest.mark.parametrize("lose", [(), ("cancelled",)])
async def test_a_cancelled_call_stays_cancelled(lose: tuple[str, ...]) -> None:
    authority = Authority(*lose)
    with pytest.raises(asyncio.CancelledError):
        await run(authority, Provider(asyncio.CancelledError()))
    assert authority.seen == ["started", *([] if lose else ["cancelled"])]
