"""`HttpFilesApi` and `volumes_provider` against the fake Files API served over loopback HTTP."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest
from batten.contracts import Actor
from batten.databricks.volumes import FilesBounds
from batten.databricks.volumes.fake import FakeFilesApi
from batten.hosting.databricks._files import FilesHost, HttpFilesApi, volumes_provider
from batten.hosting.databricks._probes import PROBES, Run
from batten.hosting.databricks.identity import ForwardedCredentials, TokenVault
from batten.storage import Any, Limits, StorageError

ROOT = "/Volumes/fabricated/lab/objects/app-a"
LIMITS = {
    "max_object_bytes": 65536,
    "max_chunk_bytes": 32,
    "max_page_items": 2,
    "max_scan_entries": 4,
    "max_key_bytes": 256,
    "max_depth": 8,
    "max_cursor_bytes": 4096,
    "cursor_ttl_seconds": 60,
    "operation_timeout_ms": 10000,
    "max_transfer_buffer_bytes": 65536,
    "max_active_transfers": 4,
    "max_parts": 8,
    "max_part_bytes": 1024,
    "max_active_uploads": 4,
    "max_retained_uploads": 8,
    "upload_ttl_seconds": 60,
    "max_parallel_parts": 2,
    "max_backend_requests_per_page": 8,
    "max_page_buffer_bytes": 65536,
    "max_retry_attempts": 3,
}
BINDING = {
    "provider": "batten.databricks.volumes",
    "resource": "attachments",
    "workspace_ref": "default",
    "volume_root": ROOT,
    "authority_ref": "app",
    "limits": LIMITS,
}


class Served:
    def __init__(self) -> None:
        self.fake = FakeFilesApi()
        self.authorization: list[str | None] = []
        self.targets: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self) -> None:
                outer.authorization.append(self.headers.get("Authorization"))
                outer.targets.append(self.path)
                url = urlsplit(self.path)
                prefix = "/api/3.0/fs/"
                size = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(size) if size else b""
                sent = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower() not in {"authorization", "host"}
                }
                response = outer.fake.request(
                    self.command,
                    url.path.removeprefix(prefix),
                    query=dict(parse_qsl(url.query)),
                    headers=sent,
                    body=body,
                    timeout=5,
                )
                data = response.read()
                self.send_response(response.status)
                for name, value in response.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

            do_GET = do_PUT = do_POST = do_DELETE = do_HEAD = _serve

            def log_message(self, format: str, *args: object) -> None:
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def served() -> Iterator[Served]:
    found = Served()
    yield found
    found.stop()


class Authority:
    def __init__(self, subject: str = "sam", kind: str = "person") -> None:
        self.subject, self.kind = subject, kind
        self.identity = f"{subject}/{kind}"

    async def check(self, operation: str, key: str, features: frozenset[str]) -> None:
        return None

    async def observe(
        self,
        operation: str,
        code: str,
        effect: str,
        incident_id: str,
        metrics: object,
    ) -> None:
        return None


class Tokens:
    def __init__(self, tokens: dict[str, str]) -> None:
        self.tokens = tokens

    async def credential(self, actor: Actor) -> str | None:
        return self.tokens.get(actor.subject)


def host(served: Served) -> FilesHost:
    return FilesHost(
        served.url,
        lambda: {"Authorization": "Bearer fabricated-app-token"},
        FilesBounds("3.0", 16, 1 << 20, 10_000, 1000, 1 << 24),
        loopback_http=True,
    )


async def test_the_app_credential_round_trips_over_http(served: Served) -> None:
    provider = volumes_provider(BINDING, host(served), None)
    await provider.prepare()
    store = provider.bind(Authority())
    await store.write(
        "reviews/demo.txt",
        b"0123456789",
        condition=Any(),
    )
    async with store.open_read("reviews/demo.txt", offset=2, length=4) as stream:
        assert b"".join([c async for c in stream]) == b"2345"
    assert (await store.list(prefix="reviews/", limit=2)).items[
        0
    ].key == "reviews/demo.txt"
    assert (await store.stat("reviews/demo.txt")).size_bytes == 10
    assert set(served.authorization) == {"Bearer fabricated-app-token"}
    assert not any("fabricated-app-token" in t for t in served.targets)
    await provider.aclose()


async def test_the_default_credential_is_the_persons_own_token(served: Served) -> None:
    person = {k: v for k, v in BINDING.items() if k != "authority_ref"}
    provider = volumes_provider(person, host(served), Tokens({"sam": "tok-sam"}))
    await provider.prepare()
    sam = provider.bind(Authority("sam"))
    await sam.write("a", b"x", condition=Any())
    assert set(served.authorization) == {"Bearer tok-sam"}
    for who in (Authority("kim"), Authority("sam", "batch"), Authority("", "service")):
        with pytest.raises(StorageError) as refused:
            await provider.bind(who).stat("a")
        assert (refused.value.code, refused.value.effect) == ("denied", "none")
    assert served.authorization.count("Bearer tok-sam") == len(served.authorization)
    await provider.aclose()


async def test_a_files_binding_reads_the_token_the_gate_holds(served: Served) -> None:
    person = {k: v for k, v in BINDING.items() if k != "authority_ref"}
    provider = volumes_provider(person, host(served), ForwardedCredentials())
    assert provider.credential_mode == "person"
    await provider.prepare()
    store = provider.bind(Authority("user:sam@example.org"))
    with TokenVault().hold(Actor("user:sam@example.org", "1@2"), "tok-sam"):
        await store.write("a", b"x", condition=Any())
    assert set(served.authorization) == {"Bearer tok-sam"}
    sent = len(served.authorization)
    with pytest.raises(StorageError, match="denied"):
        await store.stat("a")
    assert len(served.authorization) == sent
    await provider.aclose()


def test_a_binding_the_host_does_not_recognize_is_refused(served: Served) -> None:
    for bad in (
        {**BINDING, "authority_ref": "everyone"},
        {**BINDING, "workspace_ref": "other"},
        {**BINDING, "provider": "somebody.else"},
        {**BINDING, "extra": 1},
        {**BINDING, "files_api": "2.0"},
        {**BINDING, "volume_root": "/Volumes/c/s"},
        {**BINDING, "volume_root": f"{ROOT}/.batten-assigned"},
        {**BINDING, "limits": {"nonsense": 1}},
    ):
        with pytest.raises(ValueError):
            volumes_provider(bad, host(served), Tokens({}))
    with pytest.raises(ValueError):
        volumes_provider(BINDING, FilesHost(served.url), None)
    with pytest.raises(ValueError):
        volumes_provider(
            {k: v for k, v in BINDING.items() if k != "authority_ref"},
            host(served),
            None,
        )


def test_the_transport_refuses_anything_but_a_bare_https_origin() -> None:
    bounds = FilesBounds()
    for url in (
        "http://example.com",
        "https://example.com/path",
        "https://u:p@example.com",
        "ftp://x",
    ):
        with pytest.raises(ValueError):
            HttpFilesApi(url, dict, bounds)
    with pytest.raises(ValueError):
        HttpFilesApi("http://example.com", dict, bounds, loopback_http=True)
    assert Limits(**LIMITS)


def test_every_probe_runs_to_the_end_against_the_fake(served: Served) -> None:
    api = HttpFilesApi(
        served.url,
        lambda: {"Authorization": "Bearer fabricated"},
        FilesBounds(),
        loopback_http=True,
    )
    run = Run(api, "/Volumes/fabricated/lab/batten-test-objects/batten-test-abc")
    for name, probe in PROBES.items():
        if name != "P12":
            probe(run)
    assert [line.split(":")[0] for line in run.out] == [
        f"P{n}" for n in range(1, 15) if n != 12
    ]
