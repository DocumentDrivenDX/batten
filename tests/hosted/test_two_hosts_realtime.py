"""A message published through one host reaches a named subscriber on the other (SD-040 3.7).

Two hosts of one release on one database. The channel is addressed to a named person; nothing here
asserts anything about channels open to everyone, audience roles or permanent ids."""

from __future__ import annotations

import inspect
from pathlib import Path

import psycopg
import pytest
from approval_desk.operations import DECLARED, ENTITLEMENTS, ApprovalOperations
from batten.capabilities import Context, Hook, Proceed
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.postgres.realtime import PostgresRealtimeRelay
from batten.realtime import channel
from batten.umf_postgres.local.tables import grant_batch
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from table_deployment import ANA, CAM, SUBJECTS
from test_served_tables import STORES, Place, cohort, install
from two_hosts import Host, HostSpec, Stream, two_hosts

pytestmark = pytest.mark.integration

__all__ = ["cohort", "lakebase_fake"]

POLL = 0.5
LATENCY = 2 * POLL + 1.0
OPERATIONS = (*DECLARED,)
MAY_CALL = {
    "list": ["member"],
    "get": ["member"],
    "locate": ["member"],
    "submit": ["member"],
    "decide": ["reviewer"],
}
DECLARED_REALTIME = {
    "stores": {**STORES, "realtime": {"audiences": {}}},
    "messaging": [],
    "hooks": ["submit"],
    "realtime": {"channels": [{"id": "inbox", "payload": "notice", "scope": "user"}]},
}


async def announce(
    call: OperationCall, context: Context, _proceed: Proceed
) -> OperationOutcome:
    """`submit` publishes its title, `<person>|<text>`, to that person's inbox."""
    person, _, text = str(call.inputs["title"]).partition("|")
    await channel(context, "inbox").publish({"text": text}, to=person)
    return OperationOutcome("succeeded", call.key or "", {})


HOOKS: dict[str, Hook] = {"submit": announce}


async def workspace(token: str) -> tuple[str, str, frozenset[str]]:
    """The people's workspace, as the hosts' token verifier sees it."""
    return SUBJECTS[token].split("@")[0], token.removeprefix("user:"), frozenset()


def bindings() -> DatabricksBindings:
    return DatabricksBindings(execution=ApprovalOperations, hooks=HOOKS)


def release(fake: LakebaseFake, database: str, path: Path) -> Place:
    return Place(
        fake,
        database,
        path,
        "standalone",
        bindings(),
        workspace,
        authorization=None,
        operations=OPERATIONS,
        may_call=MAY_CALL,
        entitlements=ENTITLEMENTS,
        stores=DECLARED_REALTIME,
    )


SPECS = (HostSpec("first", verifier=workspace), HostSpec("second", verifier=workspace))


def prepare(fake: LakebaseFake, database: str) -> None:
    install(fake, database)
    with psycopg.connect(fake.provisioning_dsn(database), autocommit=True) as db:
        grant_batch(db, APP)


async def publish(host: Host, sender: str, text: str, to: str) -> None:
    """`to` is a person's login; the message is addressed to their permanent id."""
    named = "workspace-user:" + SUBJECTS[to].split("@")[0]
    sent = await host.call(sender, "submit", f"key-{text}", title=f"{named}|{text}")
    assert sent.status_code == 200, sent.text


async def subscribed(source: Host, stream: Stream, person: str) -> None:
    """Publish probes until the stream sees one, so the watcher's cursor is in place
    before the message under test. A message sent before it is, by design, not seen."""
    for number in range(20):
        await publish(source, ANA, f"probe-{number}", person)
        try:
            await stream.until("probe-", seconds=POLL)
            return
        except TimeoutError:
            continue
    raise AssertionError("the subscriber's host never saw a probe")


def test_the_check_assumes_the_relays_poll_interval() -> None:
    default = inspect.signature(PostgresRealtimeRelay).parameters["poll_interval_s"]
    assert default.default == POLL


@pytest.mark.parametrize(
    ("sender", "viewer"), [("first", "second"), ("second", "first")]
)
async def test_a_message_published_through_one_host_reaches_a_named_subscriber_on_the_other(
    lakebase_fake: LakebaseFake, tmp_path: Path, sender: str, viewer: str
) -> None:
    async with two_hosts(
        lakebase_fake, tmp_path, release, SPECS, prepare=prepare
    ) as hosts:
        source, there = hosts[sender], hosts[viewer]
        async with there.stream(CAM, "inbox") as stream:
            assert stream.status == 200
            await subscribed(source, stream, CAM)
            await publish(source, ANA, "invoice-7", CAM)
            await stream.until("invoice-7", seconds=LATENCY)
            assert [m["value"] for m in stream.messages()].count({
                "text": "invoice-7"
            }) == 1
