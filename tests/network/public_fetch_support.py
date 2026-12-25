"""Shared fakes and helpers for the public-fetch tests."""

import pytest
from batten.network.egress import (
    Caps,
    EgressError,
    RawResponse,
    create_egress,
    parse_connections,
)
from batten.network.egress.address import PUBLIC_ONLY

PUBLIC_ITEM = {"id": "pages", "public": {"per_minute": 3}, "methods": ["GET"]}
OPEN = Caps(public_fetch={"pages": 10})


class Fake:
    """A transport that keeps the public-address rule, as a deployed host requires."""

    address_policy = PUBLIC_ONLY

    def __init__(self, response=None):
        self.calls = []
        self.response = response or RawResponse(200, {}, b"<html>")

    async def send(self, **kwargs):
        self.calls.append(kwargs)
        return self.response

    def isolated(self):
        return self


class Audit:
    def __init__(self):
        self.events = []

    async def observe(self, connection, method, status, duration_ms, *, host=None):
        self.events.append((connection, method, status, host))


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def pages(transport=None, item=None, caps=OPEN, **kw):
    specs = parse_connections([item or PUBLIC_ITEM])
    return create_egress(specs, transport or Fake(), caps, **kw).connection("pages")


def refused(code):
    return pytest.raises(EgressError, match=code)
