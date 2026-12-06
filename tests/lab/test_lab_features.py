"""Every provider feature, used directly through the context a host builds for a scope.
No hooks and no application code: the declaration admitted, the operator's local
providers bound, and each capability called the way an application would call it."""

import asyncio
from dataclasses import replace

import pytest
from batten.capabilities import HostCapabilities
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.governed import source
from batten.graph import PutEdge, PutNode, graph
from batten.jobs import job, schedule
from batten.messaging import OutgoingMessage, for_resource, payloads
from batten.model import alias
from batten.notify import NotifyError, channel
from batten.platform import assets
from batten.realtime import AudienceAccess, Broker
from batten.services import Binder, Operator, services
from batten.vector import Item, collection
from conftest import OPERATOR, SETTINGS, Capture, Gate, Lab

# `lab.capture.frames` holds (subject, operation, status) for every audited call.


def audited(lab: Lab, operation: str) -> bool:
    """The call was audited, and succeeded (some statuses add counts: `ok in=3 out=2`)."""
    return any(
        op == operation and status.startswith(("ok", "resolved"))
        for _, op, status in lab.capture.frames
    )


async def test_a_secret_resolves_by_purpose_and_never_prints(lab: Lab):
    secret = await lab.context.secrets().resolve("crm-api")
    assert secret.reveal() == OPERATOR["secrets"]["crm-api"]
    assert OPERATOR["secrets"]["crm-api"] not in repr(lab.capture.frames)
    assert audited(lab, "secret:crm-api")


async def test_a_connection_carries_the_secret_and_a_public_one_does_not(lab: Lab):
    egress = lab.context.egress()
    posted = await egress.connection("crm").request("POST", "/leads", json={"n": 1})
    fetched = await egress.connection("public-feed").request("GET", "/items")
    assert (posted.status, fetched.status) == (200, 200)
    calls = lab.transport.calls
    token = OPERATOR["secrets"]["crm-api"]
    assert calls[0]["headers"]["Authorization"] == "Bearer " + token
    assert "Authorization" not in calls[1]["headers"]


async def test_the_ontology_reads_and_invokes_as_the_person(lab: Lab):
    onto = lab.context.ontology()
    rows = await onto.read("shop", "select id, total from Order", limit=5)
    assert rows.columns == ("id", "total") and rows.served_by == "memory"
    receipt = await onto.invoke("place-order", {"sku": "a"}, key="order-1")
    assert (receipt.created, receipt.token) == (1, "tok-1")
    assert audited(lab, "ontology:read:shop")
    assert audited(lab, "ontology:invoke:place-order")


async def test_a_job_is_started_once_per_key(lab: Lab):
    started = await job(lab.context, "import").start({"file": "a"}, run_key="k1")
    again = await job(lab.context, "import").start({"file": "a"}, run_key="k1")
    record = await started.record()
    assert (record.state, record.started_by) == ("queued", "sam")
    assert (await again.record()).run_id == record.run_id
    assert audited(lab, "jobs:start:import")


async def test_both_kinds_of_schedule_report_their_next_firing(lab: Lab):
    nightly = await schedule(lab.context, "nightly").next_firings(2)
    interval = await schedule(lab.context, "every-90-minutes").next_firings(2)
    assert [t.hour for t in nightly] == [2, 2]
    assert (interval[1] - interval[0]).total_seconds() == 90 * 60
    paused = schedule(lab.context, "nightly")
    await paused.pause()
    assert audited(lab, "schedules:pause:nightly")


async def test_a_notification_renders_the_template_and_sends_once(lab: Lab):
    values = {"name": "Sam", "number": 7, "state": "paid"}
    mail = channel(lab.context, "mail")
    one = await mail.send("sam", "welcome", values, key="k1")
    two = await mail.send("sam", "welcome", values, key="k1")
    assert one == two
    outbox = lab.outbox
    (sent,) = outbox.messages
    assert (sent.address, sent.subject) == (
        OPERATOR["notify"]["directory"]["sam"],
        "Hi Sam",
    )
    assert "Invoice" not in repr(lab.capture.frames)


async def test_a_notification_is_sent_once_across_two_hosts(bindings):
    """Two hosts that share a ledger and a provider send one message for one key."""
    first = bindings["notify"]
    second = replace(first)  # a second binding value over the same ledger and backend
    hosts = []
    for notify in (first, second):
        caps = HostCapabilities(
            Gate(), Capture(), SETTINGS, **{**bindings, "notify": notify}
        )
        scope = ExecutionScope(ArtifactRef("lab", "d"), Actor("sam"), "r", 10**9, "l")
        hosts.append(caps.context(scope))
    values = {"name": "Sam", "number": 7, "state": "paid"}
    one = await channel(hosts[0], "mail").send("sam", "welcome", values, key="shared")
    two = await channel(hosts[1], "mail").send("sam", "welcome", values, key="shared")
    assert one == two and len(first.channels["mail"].backend.messages) == 1


async def test_a_notification_stops_at_the_operator_ceiling(lab: Lab):
    values = {"name": "Sam", "number": 7, "state": "paid"}
    mail = channel(lab.context, "mail")
    for key in ("a", "b"):
        await mail.send("sam", "welcome", values, key=key)
    with pytest.raises(
        NotifyError, match="backpressure"
    ):  # per_recipient=2 in the lab binding
        await mail.send("sam", "welcome", values, key="c")
    assert len(lab.outbox.messages) == 2
    assert lab.capture.frames[-1][2] == "backpressure"


async def test_notification_audit_omits_address_subject_body_and_values(lab: Lab):
    values = {"name": "NAMEMARK", "number": 7, "state": "STATEMARK"}
    await channel(lab.context, "mail").send("sam", "welcome", values, key="k")
    seen = repr(lab.capture.frames)
    for planted in (
        OPERATOR["notify"]["directory"]["sam"],
        "NAMEMARK",
        "STATEMARK",
        "Invoice",
        "Hi ",
    ):
        assert planted not in seen
    assert audited(lab, "notify:send:mail:sam")


async def test_the_graph_applies_atomically_and_keeps_history(lab: Lab):
    g = graph(lab.context)
    receipt = await g.apply(
        [
            PutNode("sam", "person", {"name": "Sam"}, expect=0),
            PutNode("t1", "task", {"title": "Ship"}, expect=0),
            PutEdge("e1", "assigned", "t1", "sam"),
        ],
        receipt_key="seed",
    )
    assert receipt.changes == 3
    (edge,) = await g.neighbors("sam", direction="in", edge_type="assigned")
    assert edge.source == "t1"
    await g.apply([PutNode("t1", "task", {"title": "Done"}, expect=1)], receipt_key="2")
    assert [r.version for r in await g.history("node:t1")] == [2, 1]
    assert audited(lab, "graph:apply")


@pytest.mark.parametrize("realtime_relay", ["none", "memory-bus"], indirect=True)
async def test_a_realtime_publish_reaches_the_connected_viewer(lab: Lab):
    broker = lab.broker
    viewer = await broker.subscribe("invoices", "kim")
    delivered = await lab.context.realtime().channel("invoices").publish({"id": "i1"})
    message = await viewer.receive(0.1)
    assert delivered == 1 and message is not None and message.value == {"id": "i1"}
    assert audited(lab, "realtime:publish:invoices")


@pytest.mark.parametrize("realtime_relay", ["memory-bus"], indirect=True)
async def test_a_realtime_publish_reaches_a_viewer_on_another_instance(lab: Lab):
    assert lab.bus is not None
    other = Broker(
        AudienceAccess({"invoices": "everyone"}, lambda subject: True),
        relay=lab.bus.instance(),
    )
    other.admit([lab.broker.spec("invoices")])
    viewer = await other.subscribe("invoices", "kim")
    await asyncio.sleep(0)
    delivered = await lab.context.realtime().channel("invoices").publish({"id": "i2"})
    message = await viewer.receive(0.1)
    assert delivered == 0 and message is not None and message.value == {"id": "i2"}
    assert audited(lab, "realtime:publish:invoices")


async def test_governed_data_is_read_and_written_under_the_persons_grant(lab: Lab):
    table = source(lab.context, "invoices")
    await table.insert({"id": "inv-1", "status": "open", "total": 10.5})
    await table.update({"status": "paid"}, where={"id": "inv-1"})
    result = await table.query(["id", "status"], where={"id": "inv-1"})
    assert result.rows == (("inv-1", "paid"),) and result.platform == "sqlite"
    assert audited(lab, "governed:write:invoices")


async def test_a_model_alias_completes_and_returns_structured_output(lab: Lab):
    messages = [{"role": "user", "content": "Summarize"}]
    plain = await alias(lab.context, "summarize").complete(messages)
    assert (plain.usage.input_tokens, plain.usage.output_tokens) == (3, 2)
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    structured = await alias(lab.context, "extract").complete(messages, schema=schema)
    assert structured.value == {}
    assert audited(lab, "model:complete:summarize")


async def test_vectors_rank_nearest_first_and_hide_what_the_caller_cannot_read(
    lab: Lab,
):
    docs = collection(lab.context, "docs")
    await docs.upsert([
        Item("a", [1, 0, 0], ["*"], {"kind": "note", "year": 2025}),
        Item("b", [0, 1, 0], ["kim"], {"kind": "memo", "year": 2024}),
    ])
    assert [m.id for m in await docs.query([1, 0, 0], k=5)] == ["a"]
    assert [m.id for m in await docs.query([1, 0, 0], filter={"kind": "memo"})] == []
    assert audited(lab, "vector:query:docs")


async def test_messaging_publishes_receives_and_settles(lab: Lab):
    reviews = for_resource(lab.context, "reviews")
    payload = await payloads(lab.context).encode("review-json-v1", {"doc": "d1"})
    first = await reviews.publish(OutgoingMessage("m1", payload))
    assert first.deduplicated is False
    work = reviews.subscription("work")
    (delivery,) = await work.receive(limit=1, wait_ms=0, visibility_ms=1000)
    assert await payloads(lab.context).decode(delivery.message.payload) == {"doc": "d1"}
    assert (await work.extend(delivery.receipt, visibility_ms=2000)).visible_until
    assert (await work.ack(delivery.receipt)).state == "acked"
    events = for_resource(lab.context, "events")
    await events.publish(OutgoingMessage("e1", payload))
    for name in ("audit", "email"):
        (got,) = await events.subscription(name).receive(
            limit=1, wait_ms=0, visibility_ms=1000
        )
        assert got.subscription == name


async def test_platform_assets_resolve_to_what_the_deployment_made(lab: Lab):
    client = assets(lab.context)
    assert client.requirements() == ("customer-table", "review-table")
    found = await client.resolve("review-table")
    assert found is not None and found.access == ("read", "write")
    assert audited(lab, "platform:resolve:review-table")


async def test_a_service_binding_is_used_once_the_operator_activates_it(lab: Lab):
    config = lab.services
    binder = Binder(
        config.catalog,
        {"table": frozenset({("table.read", "1")})},
        config.store,
        "prod",
    )
    binding = await binder.issue("need@1", "res-1", Operator("ops", True))
    await binder.activate(binding, Operator("ops", True))
    handle = await services(lab.context).use("customers")
    assert handle is not None and handle.resource == "res-1"
    assert audited(lab, "services:use:customers")


async def test_the_browser_renders_an_approved_source(lab: Lab):
    rendered = await lab.context.browser().source("brand").render(format="png")
    assert rendered.content_type == "image/png" and rendered.data.startswith(b"\x89PNG")
    assert audited(lab, "browser:render:brand")
