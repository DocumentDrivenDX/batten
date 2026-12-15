"""Uploads and downloads on the deployed Databricks host, on local PostgreSQL 18: a token one
instance issued is honoured once, by any instance, for the person it was issued to. The UMF
worker is a fake and storage is a local directory or a fake Files API; nothing here ran on a
workspace."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import httpx2 as httpx
import psycopg
import pytest
from _transfer_hooks import BODY, hooks
from batten.asgi import Transfers
from batten.capabilities import (
    StorageBindingConfig,
)
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._files import volumes_provider
from batten.hosting.databricks.embedded import EmbeddedHost
from batten.hosting.databricks.identity import ForwardedCredentials
from batten.permissions import PermissionsError
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from batten.storage.local import create_store, initialize
from pgsupport import LOGIN, PgServer, q
from starlette.applications import Starlette
from test_databricks_capabilities import Provider, approve
from test_databricks_embedded import KEY, example
from test_databricks_files import BINDING, LIMITS, Served
from test_databricks_files import host as files_host
from test_databricks_jobs_deployment import POLICY, build
from test_databricks_realtime import HOST, ORIGIN
from test_local_transfers import SETTINGS, limits

pytestmark = pytest.mark.integration
SAM, KIM = "user:sam@example.org", "user:kim@example.org"
SUBJECTS = {SAM: "1@9", KIM: "2@9"}
PEOPLE = {
    "identityBindings": [
        {"principal": who, "subject": subject, "key": subject}
        for who, subject in SUBJECTS.items()
    ],
    "roles": [{"role": "member", "principals": [SAM, KIM]}],
}
STORES = {
    "schema": "batten_store",
    "components": ["audit", "permissions", "transfers"],
    "sharesApplicationData": True,
}
OPERATIONS = ("attach", "attach_new", "fetch", "fetch_new", "overwrite", "look")
ACTIONS: tuple[dict[str, object], ...] = tuple(
    {"id": name, "authorization": POLICY} for name in OPERATIONS
)


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


class Person:
    """One signed-in person's browser, at one instance."""

    def __init__(
        self, client: httpx.AsyncClient, subject: str, token: str | None = None
    ) -> None:
        self._client = client
        self._headers = {
            "x-forwarded-email": subject.removeprefix("user:"),
            "x-forwarded-user": SUBJECTS[subject],
            "x-forwarded-host": HOST,
            "origin": ORIGIN,
        }
        if token is not None:
            self._headers["x-forwarded-access-token"] = token

    async def send(self, method: str, path: str, **more: Any) -> httpx.Response:
        headers = {**self._headers, **more.pop("headers", {})}
        return await self._client.request(method, path, headers=headers, **more)

    async def issue(self, operation: str, name: str = "figures") -> dict[str, Any]:
        reply = await self.send(
            "POST",
            f"/api/operations/{operation}",
            json={"inputs": {"name": name}, "key": "a" * 32},
        )
        assert reply.status_code == 200, reply.text
        return reply.json()["result"]

    async def put(self, token: str, **extra: str) -> httpx.Response:
        headers = {"x-batten-transfer": token, "content-type": "text/csv", **extra}
        return await self.send("PUT", "/api/transfers", content=BODY, headers=headers)

    async def get(self, token: str) -> httpx.Response:
        headers = {"x-batten-transfer": token}
        return await self.send("POST", "/api/transfers", headers=headers)


class Place:
    """A migrated database, one directory of objects and a prepared deployment, from which
    each call to `instance` starts another host of the same application."""

    def __init__(self, path: Path, server: PgServer, database: str, mode: str) -> None:
        self.path, self.server, self.database, self.mode = path, server, database, mode
        self.count = 0
        self.storage: Callable[[], StorageBindingConfig] = lambda: (
            StorageBindingConfig({
                "attachments": create_store(path / "objects", limits())
            })
        )

    def deployment(self, settings: object = SETTINGS, stores: object = STORES):
        return load(
            *self._built(
                {**settings, "hooks": list(OPERATIONS), "stores": stores}  # ty: ignore[invalid-argument-type]
            )
        )

    def _built(self, capabilities: object) -> tuple[Path, Path, str]:
        archive, directory, approval = build(
            self.path, None, PEOPLE, capabilities, ACTIONS, self.mode
        )
        return directory, archive, approval

    def app(self, deployment: Deployment, transfers: Transfers, **more: Any):
        self.count += 1
        bindings = DatabricksBindings(
            hooks=hooks(transfers),
            storage=more.pop("storage", None) or self.storage(),
            transfers=transfers,
        )
        database = self.server.conninfo(LOGIN, self.database)
        audit = self.path / f"audit-{self.count}"
        if self.mode == "standalone":
            return standalone.create_app(
                deployment, database, ORIGIN, audit, bindings, ledger_key=KEY, **more
            )
        more.setdefault("verifier", None)
        host = EmbeddedHost(
            deployment,
            database,
            origin=ORIGIN,
            audit=audit,
            bindings=bindings,
            ledger_key=KEY,
            **more,
        )
        return example().create_app(host)

    async def approved(self, deployment: Deployment) -> None:
        """The first start submits the release's requests; an operator approves them."""
        with pytest.raises(PermissionsError, match="permission_pending"):
            async with started(self.app(deployment, Transfers())):
                pytest.fail("the host opened")
        source = ConnectionSource(
            SourceSettings(self.server.conninfo(LOGIN, self.database), "batten_store")
        )
        try:
            store = PostgresEventStore(source, keys=LedgerKeys(KEY))
            await approve(store, deployment)  # ty: ignore[invalid-argument-type]
        finally:
            await source.aclose()

    def sql(self, statement: str) -> list[tuple[Any, ...]]:
        with psycopg.connect(
            self.server.conninfo("postgres", self.database), autocommit=True
        ) as db:
            found = db.execute(q(statement))
            return found.fetchall() if found.description else []

    def frames(self) -> list[tuple[Any, ...]]:
        return self.sql(
            "SELECT actor, operation, status FROM batten_store.audit_events"
            " WHERE operation LIKE 'transfer:%' ORDER BY seq"
        )


@asynccontextmanager
async def started(app: Starlette) -> AsyncGenerator[httpx.AsyncClient]:
    app.middleware_stack = (
        app.build_middleware_stack()
    )  # a server's first call does this
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN
        ) as client,
    ):
        yield client


@pytest.fixture(params=["standalone", "embedded"])
async def place(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> Place:
    found = Place(tmp_path, pg_server, new_database(True), request.param)
    await initialize(tmp_path / "objects")

    @contextmanager
    def stage(*_: object):
        root = tmp_path / f"stage-{found.count}"
        root.mkdir(exist_ok=True)
        yield Provider(), root

    monkeypatch.setattr(_serving, "stage", stage)
    return found


async def test_one_instance_issues_and_another_honours_once(place: Place) -> None:
    deployment = place.deployment()
    await place.approved(deployment)
    async with (
        started(place.app(deployment, Transfers())) as one,
        started(place.app(deployment, Transfers())) as two,
    ):
        here, there = Person(one, SAM), Person(two, SAM)
        token = (await here.issue("attach"))["token"]
        sent = await there.put(token)
        assert (sent.status_code, sent.json()["size_bytes"]) == (200, len(BODY))
        replayed = [await here.put(token), await there.put(token)]
        token = (await there.issue("fetch"))["token"]
        got = await here.get(token)
        assert (got.status_code, got.content) == (200, BODY)
        assert got.headers["content-disposition"].startswith("attachment;")
        assert got.headers["x-content-type-options"] == "nosniff"
        assert got.headers["cache-control"] == "no-store"
        replayed += [await here.get(token), await there.get(token)]
        token = (await here.issue("fetch"))["token"]
        replayed.append(await Person(two, KIM).get(token))
        unknown = await there.get("never-issued")
        for reply in (*replayed, unknown):
            assert (reply.status_code, reply.json()) == (
                403,
                {"status": "denied", "code": "transfer_refused"},
            )
    issued = [("started",), ("succeeded",)]
    assert place.frames() == [
        *[(SAM, "transfer:issue:attach", *status) for status in issued],
        (SAM, "transfer:attach", "started"),
        *[(SAM, "transfer:unknown", "denied")] * 2,
        *[(SAM, "transfer:issue:fetch", *status) for status in issued],
        (SAM, "transfer:fetch", "started"),
        *[(SAM, "transfer:unknown", "denied")] * 2,
        *[(SAM, "transfer:issue:fetch", *status) for status in issued],
        (KIM, "transfer:fetch", "denied"),
        (SAM, "transfer:unknown", "denied"),
    ]


async def test_instances_racing_on_one_token_move_one_object(place: Place) -> None:
    deployment = place.deployment()
    await place.approved(deployment)
    async with (
        started(place.app(deployment, Transfers())) as one,
        started(place.app(deployment, Transfers())) as two,
    ):
        people = [Person(one, SAM), Person(two, SAM)]
        token = (await people[0].issue("attach"))["token"]
        replies = await asyncio.gather(*(p.put(token) for p in people * 2))
        assert sorted(r.status_code for r in replies) == [200, 403, 403, 403]


async def test_an_expired_token_is_refused_by_every_instance(place: Place) -> None:
    deployment = place.deployment()
    await place.approved(deployment)
    async with (
        started(place.app(deployment, Transfers())) as one,
        started(place.app(deployment, Transfers())) as two,
    ):
        for client in (one, two):
            token = (await Person(one, SAM).issue("attach"))["token"]
            place.sql(
                "UPDATE batten_store.transfer_tokens"
                " SET expires_at = now() - interval '1 second'"
            )
            reply = await Person(client, SAM).put(token)
            assert (reply.status_code, reply.json()["code"]) == (
                403,
                "transfer_refused",
            )


async def test_the_gate_and_the_record_come_before_a_transfer(place: Place) -> None:
    deployment = place.deployment()
    await place.approved(deployment)
    async with started(place.app(deployment, Transfers())) as client:
        sam = Person(client, SAM)
        token = (await sam.issue("attach"))["token"]
        assert (await sam.put(token, origin="https://evil.test")).status_code == 403
        stranger = {"x-forwarded-email": "stranger@example.org"}
        assert (await sam.put(token, **stranger)).status_code == 403
        other = await sam.put(token, **{"x-batten-actor": KIM})
        assert other.json() == {"status": "actor_changed"}
        place.sql("ALTER TABLE batten_store.audit_events RENAME TO elsewhere")
        lost = await sam.put(token)
        assert (lost.status_code, lost.json()["code"]) == (503, "capture_unavailable")
        place.sql("ALTER TABLE batten_store.elsewhere RENAME TO audit_events")
        missing = await sam.get((await sam.issue("fetch"))["token"])
        assert (missing.status_code, missing.json()["status"]) == (404, "not_found")


async def test_a_host_without_the_token_table_or_storage_does_not_start(
    place: Place,
) -> None:
    unlisted = {**STORES, "components": ["audit", "permissions"]}
    with pytest.raises(ValueError, match="stores binding to list transfers"):
        place.app(place.deployment(stores=unlisted), Transfers())
    with pytest.raises(ValueError, match="declared and bound storage"):
        place.app(place.deployment({}), Transfers())
    deployment = place.deployment()
    place.sql("DELETE FROM batten_store.store_migrations WHERE component = 'transfers'")
    with pytest.raises(ValueError, match="store migration required: transfers"):
        async with started(place.app(deployment, Transfers())):
            pytest.fail("the host opened")


async def test_a_release_whose_operator_gives_no_transfers_has_no_route(
    place: Place,
) -> None:
    deployment = place.deployment()
    await place.approved(deployment)
    app = place.app(deployment, None)  # ty: ignore[invalid-argument-type]
    async with started(app) as client:
        assert (await Person(client, SAM).get("x")).status_code == 404


@pytest.fixture
def files() -> Iterator[Served]:
    found = Served()
    yield found
    found.stop()


async def test_on_volumes_an_assigned_object_cannot_be_created_or_replaced_by_key(
    place: Place, files: Served
) -> None:
    """A fake Files API behind the real adapter, which claims no conditional writes. The
    bytes move under the token the proxy forwarded for the person who asked."""
    binding = {k: v for k, v in BINDING.items() if k != "authority_ref"}
    sizes = {"max_object_bytes": 1 << 20, "max_part_bytes": 1 << 19}
    bounds = {"max_chunk_bytes": 1 << 16, "max_transfer_buffer_bytes": 1 << 20}
    binding["limits"] = {**LIMITS, **sizes, **bounds}
    volumes = volumes_provider(binding, files_host(files), ForwardedCredentials())
    place.storage = lambda: StorageBindingConfig({"attachments": volumes})
    plain = {
        **SETTINGS["storage"][0],
        "operations": ["read", "write", "stat", "list"],
        "features": [],
        "concurrency_domain": "native",
    }
    deployment = place.deployment({"storage": [plain]})
    await place.approved(deployment)
    async with started(place.app(deployment, Transfers())) as client:
        sam = Person(client, SAM, "tok-sam")
        refused = await sam.put((await sam.issue("attach"))["token"])
        assert (refused.status_code, refused.json()["status"]) == (403, "denied")
        assert files.targets == []
        new = await sam.issue("attach_new")
        hidden = f".batten-assigned/{new['id']}"
        assert await sam.issue("overwrite", hidden) == {"code": "denied"}
        assert files.targets == []  # nobody creates it before the upload arrives
        assert (await sam.put(new["token"])).status_code == 200
        assert (await sam.put(new["token"])).status_code == 403
        assert await sam.issue("overwrite", hidden) == {"code": "denied"}
        assert await sam.issue("overwrite", new["id"]) == {"code": "written"}
        stolen = await sam.get((await sam.issue("fetch", hidden))["token"])
        assert stolen.status_code == 403
        got = await sam.get((await sam.issue("fetch_new", new["id"]))["token"])
        assert (got.status_code, got.content) == (200, BODY)
        seen = {"keys": [new["id"]], "id": new["id"], "size": len(BODY)}
        assert await sam.issue("look", new["id"]) == seen  # the listing hides the rest
        assert set(files.authorization) == {"Bearer tok-sam"}
        sent = len(files.authorization)
        tokenless = Person(client, KIM)
        lost = await tokenless.put((await tokenless.issue("attach_new"))["token"])
        assert lost.status_code == 403 and len(files.authorization) == sent


async def test_transfers_are_checked_for_a_release_with_no_hooks_or_settings(
    place: Place,
) -> None:
    stores = {**STORES, "components": ["audit", "transfers"]}
    embedded = (
        place.mode == "embedded"
    )  # only that mode may list stores for this release
    directory, archive, approval = place._built(
        {"stores": stores} if embedded else None
    )
    deployment = load(directory, archive, approval)
    assert not deployment.composed
    message = "declared and bound storage" if embedded else "list transfers"
    with pytest.raises(ValueError, match=message):
        place.app(deployment, Transfers())
    place.app(deployment, None)  # ty: ignore[invalid-argument-type]
