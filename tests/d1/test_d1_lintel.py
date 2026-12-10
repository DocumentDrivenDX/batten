"""GraphQL replay against the installed Lintel D1 candidate wheel."""

import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from dataclasses import replace

import pytest
from batten.contracts import Actor, ArtifactRef, HostConfig, HostServices, Operation
from batten.d1 import D1BatchAdapter, D1Route, GeneratedD1Execution
from batten.d1.migrations import install_prepared_d1
from batten.lintel import (
    D1ExposureRecordRoot,
    ExposureConfig,
    LintelExecution,
    d1_selected_capabilities,
)
from batten.lintel.asgi import HostScopeIngress
from batten.runtime import Host, create_host
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from lintel.graphql import create_router
from lintel.node_id import StringKeyNodeCodec
from lintel.ports import ElementRef
from lintel.projection import AdmittedPreparedApi, TrustedPreparedRef, load_prepared_api
from starlette.requests import Request
from starlette.types import ASGIApp

from .test_d1_host import (
    CALLER,
    FIXTURES,
    Authority,
    Observations,
    Primary,
    prepared_artifacts,
)

QUERY = """
query Page($after: String) {
  notes(first: 1, after: $after) {
    edges { cursor node { amount payload } }
    pageInfo { hasNextPage }
  }
  tasks(first: 1) { edges { node { taskValue } } }
}
"""


def prepared_api():
    trust = json.loads((FIXTURES / "prepared-api-trust.json").read_bytes())
    for key in ("sources", "capabilities", "limits"):
        trust[key] = tuple(map(tuple, trust[key]))
    return load_prepared_api(
        (FIXTURES / "prepared-api.json").read_bytes(), TrustedPreparedRef(**trust)
    )


def string_key(
    module: str, record: str, key: str, components: tuple[object, ...]
) -> tuple[object, ...]:
    if (
        key != "primary"
        or len(components) != 1
        or not isinstance(components[0], Mapping)
    ):
        raise ValueError("invalid test key")
    item = components[0]
    if set(item) != {"string"} or type(item["string"]) is not str:
        raise ValueError("invalid test key component")
    return (item["string"],)


async def actor_for_test(request: Request) -> Actor:
    return CALLER


async def seed(primary: Primary) -> None:
    await primary([
        ("INSERT INTO notes VALUES ('a', ?, 1, 12345678, 'first')", (CALLER.subject,)),
        ("INSERT INTO notes VALUES ('b', 'fixture-bob', 1, 101, 'hidden')", ()),
        ("INSERT INTO notes VALUES ('c', ?, 1, -250, 'third')", (CALLER.subject,)),
        ("INSERT INTO tasks VALUES ('a', ?, 'task-a')", (CALLER.subject,)),
    ])


def graphql_app(
    host: Host,
    config: ExposureConfig,
    bridge: LintelExecution,
    prepared: AdmittedPreparedApi,
) -> ASGIApp:
    codec = StringKeyNodeCodec.for_prepared_api(
        prepared,
        {
            (ElementRef(root.ref.module, root.ref.id), "primary"): string_key
            for root in config.record_roots
        },
    )
    ingress = HostScopeIngress(
        host,
        api_digest=prepared.api_digest,
        resolve_actor=actor_for_test,
        max_response_bytes=8_388_608,
    )
    app = FastAPI()
    app.include_router(create_router(prepared, bridge, codec, ingress.resolve_context))
    return ingress.wrap(app)


@pytest.mark.integration
async def test_pinned_d1_api_paginates_through_the_host_and_refuses_pin_mismatch():
    prepared = prepared_api()
    read, _ = prepared_artifacts()
    application = ArtifactRef(prepared.application, read.source_digest)
    wrappers = {"string": "string", "boolean": "boolean", "decimal": "decimalToken"}
    roots = tuple(
        D1ExposureRecordRoot(
            record.lookup,
            "records." + record.source.element.lower(),
            read.source_digest,
            read.digest,
            read.digest,
            record.key_id,
            tuple(field.source for field in record.fields),
            ("string",),
            tuple((field.source, wrappers[field.scalar]) for field in record.fields),
        )
        for record in prepared.records
    )
    config = ExposureConfig(
        application,
        prepared.api_digest,
        read.source_digest,
        (),
        prepared.capabilities,
        roots,
    )
    pins = d1_selected_capabilities(config, read, prepared)
    operations = tuple(
        Operation(root.host_operation, False, ("get_many", "connection"))
        for root in roots
    )
    routes = {
        root.host_operation: D1Route(root.ref.id, root.primary_key_id) for root in roots
    }
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        primary = Primary(db)
        database = D1BatchAdapter(primary)
        await install_prepared_d1(database, read)
        await seed(primary)
        execution = GeneratedD1Execution(
            database,
            read,
            routes,
            cursor_secret=bytes(range(32)),
            capability_pins=pins,
        )
        audit = Observations()
        host = create_host(
            HostConfig(application, operations, 8, 10, pins),
            HostServices(Authority(), audit, execution),
        )
        with pytest.raises(ValueError, match="source pins"):
            d1_selected_capabilities(
                replace(config, application=replace(application, digest=read.digest)),
                read,
                prepared,
            )
        bridge = LintelExecution(host, config, d1_artifact=read, prepared_api=prepared)
        app = graphql_app(host, config, bridge, prepared)
        async with (
            host,
            AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            assert await host.admit(application)
            before = primary.calls
            wrong = await http.post(
                "/graphql", headers={"x-lintel-api": "wrong"}, json={"query": QUERY}
            )
            assert wrong.json()["errors"][0]["extensions"]["code"] == "API_MISMATCH"
            assert primary.calls == before
            http.headers["x-lintel-api"] = prepared.api_digest
            first = (await http.post("/graphql", json={"query": QUERY})).json()["data"]
            note = first["notes"]["edges"][0]
            assert note["node"] == {"amount": "123456.78", "payload": "first"}
            assert first["notes"]["pageInfo"]["hasNextPage"] is True
            assert first["tasks"]["edges"] == [{"node": {"taskValue": "task-a"}}]
            assert primary.calls == before + 1
            second = (
                await http.post(
                    "/graphql",
                    json={"query": QUERY, "variables": {"after": note["cursor"]}},
                )
            ).json()["data"]
            assert second["notes"]["edges"][0]["node"] == {
                "amount": "-2.50",
                "payload": "third",
            }
            assert second["notes"]["pageInfo"]["hasNextPage"] is False
            assert primary.calls == before + 2
            assert (
                len([event for event in audit.events if event[3] == "succeeded"]) == 4
            )
