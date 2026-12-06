import asyncio
import base64

import pytest
from batten.chromium import AddressPolicy
from batten.chromium._proxy import JobProxy, parse_target

PUBLIC = "93.184.216.34"


class Resolver:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    async def resolve(self, host):
        self.calls.append(host)
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return list(answer)


class Echo:
    """A loopback server standing in for the checked address."""

    def __init__(self):
        self.connections = 0

    async def start(self):
        self.server = await asyncio.start_server(self._echo, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _echo(self, reader, writer):
        self.connections += 1
        writer.write(b"hello:" + await reader.read(5))
        await writer.drain()
        writer.close()

    async def stop(self):
        self.server.close()


@pytest.fixture
async def echo():
    server = Echo()
    await server.start()
    yield server
    await server.stop()


def make(resolver, echo, hosts=("brand.example.com",), budget=5):
    dialed = []

    async def dial(address, port):
        dialed.append((address, port))
        return await asyncio.open_connection("127.0.0.1", echo.port)

    proxy = JobProxy(hosts, resolver, AddressPolicy(), budget, dial)
    return proxy, dialed


async def ask(proxy, line, credential=True, body=b""):
    await proxy.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    head = line + "\r\n"
    if credential:
        token = base64.b64encode(b"job:" + proxy.credential.encode()).decode()
        head += f"Proxy-Authorization: Basic {token}\r\n"
    writer.write(head.encode() + b"\r\n" + body)
    await writer.drain()
    reply = await asyncio.wait_for(reader.read(200), 3)
    writer.close()
    await proxy.stop()
    return reply


async def test_connects_to_the_checked_address_after_one_resolution(echo):
    resolver = Resolver([PUBLIC])
    proxy, dialed = make(resolver, echo)
    reply = await ask(proxy, "CONNECT brand.example.com:443 HTTP/1.1", body=b"abcde")
    assert reply.startswith(b"HTTP/1.1 200")
    assert resolver.calls == ["brand.example.com"] and dialed == [(PUBLIC, 443)]
    assert not proxy.refused and proxy.tunnels == 1


async def test_a_name_that_changes_its_answer_is_resolved_again_per_tunnel(echo):
    resolver = Resolver([PUBLIC], ["127.0.0.1"])
    proxy, dialed = make(resolver, echo)
    await proxy.start()
    for _ in range(2):
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        token = base64.b64encode(b"job:" + proxy.credential.encode()).decode()
        writer.write(
            f"CONNECT brand.example.com:443 HTTP/1.1\r\nProxy-Authorization: Basic {token}\r\n\r\n".encode()
        )
        await writer.drain()
        await reader.read(100)
        writer.close()
    await proxy.stop()
    assert len(resolver.calls) == 2
    assert dialed == [(PUBLIC, 443)] and proxy.refused and echo.connections == 1


@pytest.mark.parametrize(
    "line",
    [
        "GET http://brand.example.com/ HTTP/1.1",
        "CONNECT brand.example.com:8443 HTTP/1.1",
        "CONNECT brand.example.com HTTP/1.1",
        "CONNECT evil.example.com:443 HTTP/1.1",
        "CONNECT 127.0.0.1:443 HTTP/1.1",
        "CONNECT [::1]:443 HTTP/1.1",
        "CONNECT user@brand.example.com:443 HTTP/1.1",
        "CONNECT BRAND.example.com:443 HTTP/1.1",
        "CONNECT brand.example.com.:443 HTTP/1.1",
        "CONNECT localhost:443 HTTP/1.1",
        "CONNECT 2130706433:443 HTTP/1.1",
    ],
)
async def test_anything_but_an_approved_connect_is_refused_without_resolving(
    echo, line
):
    resolver = Resolver([PUBLIC])
    proxy, dialed = make(resolver, echo)
    await ask(proxy, line)
    assert proxy.refused and resolver.calls == [] and dialed == []


async def test_a_private_answer_is_refused_and_never_dialled(echo):
    resolver = Resolver([PUBLIC, "10.0.0.1"])
    proxy, dialed = make(resolver, echo)
    reply = await ask(proxy, "CONNECT brand.example.com:443 HTTP/1.1")
    assert reply.startswith(b"HTTP/1.1 403") and proxy.refused and dialed == []


async def test_a_resolver_failure_is_a_refusal(echo):
    proxy, dialed = make(Resolver(TimeoutError()), echo)
    await ask(proxy, "CONNECT brand.example.com:443 HTTP/1.1")
    assert proxy.refused and dialed == []


async def test_a_missing_credential_is_challenged_and_a_wrong_one_refused(echo):
    resolver = Resolver([PUBLIC])
    proxy, _ = make(resolver, echo)
    reply = await ask(proxy, "CONNECT brand.example.com:443 HTTP/1.1", credential=False)
    assert reply.startswith(b"HTTP/1.1 407") and not proxy.refused
    other, _ = make(resolver, echo)
    await other.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", other.port)
    writer.write(
        b"CONNECT brand.example.com:443 HTTP/1.1\r\nProxy-Authorization: Basic eDp5\r\n\r\n"
    )
    await writer.drain()
    await reader.read(100)
    writer.close()
    await other.stop()
    assert other.refused and resolver.calls == []


async def test_the_tunnel_budget_is_enforced(echo):
    proxy, dialed = make(Resolver([PUBLIC]), echo, budget=0)
    await ask(proxy, "CONNECT brand.example.com:443 HTTP/1.1")
    assert proxy.refused and dialed == []


def test_parse_target():
    assert parse_target("brand.example.com:443") == "brand.example.com"
    assert parse_target("brand.example.com:80") is None
    assert parse_target("brand.exämple.com:443") is None
