from __future__ import annotations

import pytest
from batten.hosting.signin import Issuer
from support.oidc_issuer import CLIENT, ISSUER, Clock, StubIssuer


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def stub(clock: Clock) -> StubIssuer:
    return StubIssuer(clock)


@pytest.fixture
def cold(stub: StubIssuer, clock: Clock) -> Issuer:
    return Issuer(ISSUER, CLIENT, stub.transport, clock)


@pytest.fixture
async def issuer(cold: Issuer) -> Issuer:
    await cold.tick()
    return cold
