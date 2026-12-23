"""A realtime channel on a Databricks deployment that serves UMF tables, where a workspace group
admits only the people the operator added (SD-033, SD-022 slice 4). On a PostgreSQL 18 cluster
that imitates Lakebase, with a fake workspace and the identity clock moved by hand; the
keepalive is short, so the recheck needs no long wait. Fabricated people and ids. Nothing here
ran on a workspace."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

import httpx2 as httpx
import pytest
import uvicorn
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks.identity import DatabricksIdentities
from hosted_fixtures import lakebase_fake
from job_process import approve
from lakebase_fake import LakebaseFake, free_port
from starlette.applications import Starlette
from table_deployment import CAM, ORIGIN, SUBJECTS, headers
from test_add_person import ADMITTING, DAN, Workspace, add, admitting_roster, install
from test_add_person import token_of as token
from test_served_tables import KEY, STORES, Place, cohort

pytestmark = pytest.mark.integration

__all__ = ["cohort", "lakebase_fake"]

KEEPALIVE = 0.1
WINDOW = 60.0
UNIFORM = {"status": "denied", "code": "denied"}
DECLARED = {
    "stores": {**STORES, "realtime": {"audiences": {"invoices": "everyone"}}},
    "messaging": [],
    "realtime": {"channels": [{"id": "invoices", "payload": "invoice-event"}]},
}


@asynccontextmanager
async def serving(app: Starlette) -> AsyncGenerator[httpx.AsyncClient]:
    """A real server: httpx's ASGITransport buffers a whole response, so it cannot show a
    stream that stays open."""
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    while not server.started and not task.done():
        await asyncio.sleep(0.01)
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=10
        ) as client:
            yield client
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)


def signed(person: str, user: str | None = None) -> dict[str, str]:
    """The proxy's headers and the person's own token; `user` for somebody on no list."""
    if person in SUBJECTS:
        sent = headers(person)
    else:
        sent = {**headers(CAM), "x-forwarded-email": person.removeprefix("user:")}
        sent["x-forwarded-user"] = f"{user}@456"
    return {**sent, "x-forwarded-access-token": token(person)}


async def test_a_group_admits_to_a_channel_only_people_the_operator_added(
    lakebase_fake: LakebaseFake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cam is added and in the admitting group: the channel opens and goes on. Dan is in the
    group and not added: the uniform 403. When Cam leaves the group his stream ends."""
    workspace, now = Workspace(), [0.0]
    workspace.groups[DAN] = frozenset({ADMITTING})
    monkeypatch.setattr(
        standalone,
        "DatabricksIdentities",
        partial(DatabricksIdentities, clock=lambda: now[0]),
    )
    with lakebase_fake.database() as database:
        place = Place(
            lakebase_fake,
            database,
            tmp_path,
            "standalone",
            DatabricksBindings(),
            workspace.verify,
            people=admitting_roster(),
            stores=DECLARED,
        )
        await place.provision()
        install(lakebase_fake, database)
        add(lakebase_fake, database)  # Cam, before the host starts
        await approve(place)
        app = standalone.create_app(
            place.deployment,
            place.connection(),
            ORIGIN,
            place.path / "audit",
            DatabricksBindings(),
            KEEPALIVE,
            workspace.verify,
            KEY,
            host_material=os.urandom(64),
        )
        async with serving(app) as client:
            refused = await client.get(
                "/api/realtime/invoices", headers=signed(DAN, "4")
            )
            assert (refused.status_code, refused.json()) == (403, UNIFORM)
            async with client.stream(
                "GET", "/api/realtime/invoices", headers=signed(CAM)
            ) as stream:
                assert stream.status_code == 200
                chunks = stream.aiter_text()
                seen = ""
                while ": open" not in seen:
                    seen += await asyncio.wait_for(anext(chunks), 3)
                now[0] += WINDOW  # still in the group: the channel goes on
                while seen.count(": keepalive") < 3:
                    seen += await asyncio.wait_for(anext(chunks), 3)
                workspace.groups[CAM] = frozenset()  # left the group
                now[0] += WINDOW

                async def rest() -> None:
                    async for _ in chunks:
                        pass

                await asyncio.wait_for(rest(), 3)  # the stream ends
        outcomes = place.sql(
            "SELECT status FROM batten_store.audit_events"
            " WHERE operation = 'realtime:subscribe:invoices' ORDER BY seq"
        )
        reasons = place.sql(
            "SELECT status FROM batten_store.audit_events"
            " WHERE operation = 'identity:refused' ORDER BY seq"
        )
    assert [s for (s,) in outcomes] == ["ok", "revoked"]
    assert [s for (s,) in reasons] == ["not_added", "no_admitting_group"]
