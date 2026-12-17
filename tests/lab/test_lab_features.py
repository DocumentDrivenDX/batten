"""Every provider feature, used directly through the context a host builds for a scope.
No hooks and no application code: the declaration admitted, the operator's local
providers bound, and each capability called the way an application would call it."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from batten.capabilities import (
    HostCapabilities,
    PeopleError,
    PermissionBindingConfig,
    permission_drafts,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.governed import source
from batten.graph import ABSENT, PutEdge, PutNode, Ref, at_version, graph
from batten.jobs import job, schedule
from batten.messaging import OutgoingMessage, for_resource, payloads
from batten.model import alias
from batten.notify import NotifyError, channel
from batten.permissions import LOCAL_APPROVER, LOCAL_POLICY, Ledger, default_allow
from batten.permissions.sqlite import SqliteEventStore
from batten.platform import assets
from batten.realtime import AudienceAccess, Broker
from batten.services import Binder, Operator, services
from batten.storage import Absent, Any, Digest, Matches, StorageError
from batten.storage import for_resource as storage_for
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


@pytest.mark.parametrize("ontology_kind", ["session", "http"], indirect=True)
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


@pytest.mark.parametrize(
    "send_ledger_kind",
    ["memory", pytest.param("postgres", marks=pytest.mark.integration)],
    indirect=True,
)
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


@pytest.mark.parametrize(
    "send_ledger_kind",
    ["memory", pytest.param("postgres", marks=pytest.mark.integration)],
    indirect=True,
)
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


@pytest.mark.parametrize(
    "send_ledger_kind",
    ["memory", pytest.param("postgres", marks=pytest.mark.integration)],
    indirect=True,
)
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


@pytest.mark.parametrize(
    "send_ledger_kind",
    ["memory", pytest.param("postgres", marks=pytest.mark.integration)],
    indirect=True,
)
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
    sam, t1 = Ref("person", "sam"), Ref("task", "t1")
    receipt = await g.apply(
        [
            PutNode("person", "sam", {"name": "Sam"}, ABSENT),
            PutNode("task", "t1", {"title": "Ship"}, ABSENT),
            PutEdge("assigned", "e1", t1, sam),
        ],
        request_id="seed",
    )
    assert len(receipt.results) == 3
    (edge,) = (await g.neighbors(sam, direction="in", edge_type="assigned")).edges
    assert edge.source == t1
    await g.apply(
        [PutNode("task", "t1", {"title": "Done"}, at_version(1))], request_id="2"
    )
    assert [r.version for r in (await g.history("task", "t1")).revisions] == [2, 1]
    assert audited(lab, "graph:apply")


@pytest.mark.parametrize(
    "realtime_relay",
    ["none", "memory-bus", pytest.param("postgres-bus", marks=pytest.mark.integration)],
    indirect=True,
)
async def test_a_realtime_publish_reaches_the_connected_viewer(lab: Lab):
    broker = lab.broker
    viewer = await broker.subscribe("invoices", "kim")
    delivered = await lab.context.realtime().channel("invoices").publish({"id": "i1"})
    message = await viewer.receive(0.1)
    assert delivered == 1 and message is not None and message.value == {"id": "i1"}
    assert audited(lab, "realtime:publish:invoices")


@pytest.mark.parametrize(
    "realtime_relay",
    ["memory-bus", pytest.param("postgres-bus", marks=pytest.mark.integration)],
    indirect=True,
)
async def test_a_realtime_publish_reaches_a_viewer_on_another_instance(lab: Lab):
    assert lab.bus is not None
    other = Broker(
        AudienceAccess({"invoices": "everyone"}, lambda subject: True),
        relay=lab.bus.instance(),
    )
    other.admit([lab.broker.spec("invoices")])
    viewer = await other.subscribe("invoices", "kim")
    await lab.bus.settle()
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


@pytest.mark.parametrize("platform_host", ["local", "databricks"], indirect=True)
async def test_platform_assets_resolve_to_what_the_deployment_made(
    lab: Lab, platform_host: str
):
    client = assets(lab.context)
    assert client.requirements() == ("customer-table", "review-table")
    found = await client.resolve("review-table")
    assert found is not None and found.access == ("read", "write")
    if platform_host == "databricks":  # the handle is opaque: no workspace name in it
        assert "review_table" not in found.ref and "lab" not in found.ref.split("-")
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


FAB = OPERATOR["storage"]["fabricated"]


def attachments(lab: Lab):
    return storage_for(lab.context, OPERATOR["storage"]["resource"])


async def test_storage_creates_once_and_replaces_only_the_version_it_read(lab: Lab):
    store, body = attachments(lab), FAB["body"].encode()
    first = await store.write(FAB["key"], body, condition=Absent())
    with pytest.raises(StorageError) as taken:
        await store.write(FAB["key"], b"other", condition=Absent())
    assert (taken.value.code, taken.value.effect) == ("precondition_failed", "none")
    second = await store.write(
        FAB["key"], b"newer", condition=Matches(first.info.version)
    )
    with pytest.raises(StorageError) as stale:
        await store.write(FAB["key"], b"stale", condition=Matches(first.info.version))
    assert stale.value.code == "precondition_failed"
    assert (await store.stat(FAB["key"])).version == second.info.version
    with pytest.raises(StorageError) as missing:
        await store.write("absent.txt", b"x", condition=Matches(first.info.version))
    assert missing.value.code == "precondition_failed"


async def test_storage_deletes_conditionally_and_repeats_safely(lab: Lab):
    store = attachments(lab)
    written = await store.write(FAB["key"], b"v1")
    changed = await store.write(FAB["key"], b"v2", condition=Any())
    with pytest.raises(StorageError) as stale:
        await store.delete(FAB["key"], condition=Matches(written.info.version))
    assert stale.value.code == "precondition_failed"
    deleted = await store.delete(FAB["key"], condition=Matches(changed.info.version))
    assert deleted.outcome == "deleted"
    assert (await store.delete(FAB["key"])).outcome == "absent"
    assert audited(lab, "storage:delete:attachments")


async def test_storage_reads_a_range_and_verifies_the_digest(lab: Lab):
    store, body = attachments(lab), FAB["body"].encode()
    digest = Digest("sha256", hashlib.sha256(body).hexdigest())
    receipt = await store.write(FAB["key"], body, expected_digest=digest)
    assert receipt.verification is not None and receipt.verification.digest == digest
    async with store.open_read(
        FAB["key"], offset=2, length=4, condition=Matches(receipt.info.version)
    ) as ranged:
        assert b"".join([c async for c in ranged]) == body[2:6]
        assert ranged.selection.object_size_bytes == len(body)
    async with store.open_read(FAB["key"], expected_digest=digest) as whole:
        assert b"".join([c async for c in whole]) == body
    wrong = Digest("sha256", hashlib.sha256(b"wrong").hexdigest())
    with pytest.raises(StorageError) as mismatch:
        async with store.open_read(FAB["key"], expected_digest=wrong) as bad:
            [c async for c in bad]
    assert mismatch.value.code == "integrity_mismatch"


async def test_storage_lists_shallow_and_recursive_with_a_cursor(lab: Lab):
    store = attachments(lab)
    for key in ("a.txt", "b.txt", "c.txt", "d/e.txt", "d/f/g.txt"):
        await store.write(key, b"x")
    # Drain each walk: an undrained cursor is a pre-existing local provider hazard (note).
    shallow, cursor = [], None
    while True:
        part = await store.list(cursor=cursor, limit=2)
        assert len(part.items) + len(part.common_prefixes) <= 2
        shallow += [i.key for i in part.items] + list(part.common_prefixes)
        if (cursor := part.next_cursor) is None:
            break
    assert sorted(shallow) == ["a.txt", "b.txt", "c.txt", "d/"]
    seen: set[str] = set()
    page = await store.list(recursive=True, limit=2)
    while True:
        assert len(page.items) <= 2
        seen |= {item.key for item in page.items}
        if page.next_cursor is None:
            break
        page = await store.list(recursive=True, cursor=page.next_cursor, limit=2)
    assert seen == {"a.txt", "b.txt", "c.txt", "d/e.txt", "d/f/g.txt"}
    assert audited(lab, "storage:list:attachments")


async def test_storage_assembles_a_multipart_upload_in_part_order(lab: Lab):
    store = attachments(lab)
    upload = await store.begin_upload("assembled.bin")
    second = await store.write_part(upload.upload, 2, b"world")
    first = await store.write_part(upload.upload, 1, b"hello " * 3)
    receipt = await store.complete_upload(upload.upload, [first, second])
    assert receipt.info.size_bytes == 23
    async with store.open_read("assembled.bin") as stream:
        assert b"".join([c async for c in stream]) == b"hello hello hello world"
    assert (await store.abort_upload(upload.upload)).outcome == "already_complete"


async def test_storage_audits_the_resource_and_outcome_but_never_a_key(lab: Lab):
    store = attachments(lab)
    await store.write(FAB["key"], FAB["body"].encode())
    assert audited(lab, "storage:write:attachments")
    frames = repr(lab.capture.frames)
    for secret in (FAB["key"], FAB["body"]):
        assert secret not in frames
    with pytest.raises(StorageError):
        await store.write(FAB["key"], b"again")
    failed = [s for _, op, s in lab.capture.frames if s.startswith("precondition")]
    assert failed and "incident=" in failed[0]


async def test_storage_refuses_what_the_application_did_not_declare(lab: Lab):
    with pytest.raises(StorageError) as unknown:
        storage_for(lab.context, "not-declared")
    assert unknown.value.code == "denied"
    store = attachments(lab)
    first = await store.write(FAB["key"], b"x")
    # `resumable_upload` was not requested, so a durable-resume claim is refused or ignored.
    session = await store.begin_upload("pending.bin")
    assert session.state == "open"
    assert first.info.version


async def test_the_directory_names_people_and_groups(lab: Lab):
    directory = lab.context.directory()
    assert (await directory.get_current_user_identity()).subject == "sam"
    (found,) = (await directory.find_user_identities("kim")).items
    members = await directory.list_user_identities(group_id="g-1")
    assert found.id == "2" and [m.id for m in members.items] == ["1"]
    assert audited(lab, "directory:read:people:find_user_identities")
    assert audited(lab, "directory:read:members:list_user_identities")


async def test_the_ledger_stops_storage_writes_once_the_grant_is_revoked(
    bindings, tmp_path: Path
):
    ledger = Ledger(
        SqliteEventStore(tmp_path / "p.db"), LOCAL_POLICY, lambda: datetime.now(UTC)
    )
    drafts = permission_drafts(SETTINGS)
    grants = await default_allow(ledger, "capability-lab", "r1", "a" * 64, drafts)
    caps = HostCapabilities(
        Gate(),
        Capture(),
        SETTINGS,
        **bindings,
        permissions=PermissionBindingConfig(ledger, "capability-lab", "r1", grants),
    )
    scope = ExecutionScope(ArtifactRef("lab", "d"), Actor("sam"), "req-1", 10**9, "l")
    store = caps.context(scope).storage("attachments")
    await store.write(FAB["key"], b"allowed")
    item = next(i for i in grants.items if i.key == "storage/resource/attachments")
    await ledger.revoke(ledger._state.granted[item.request], "audit", LOCAL_APPROVER)
    with pytest.raises(StorageError) as denied:
        await store.write("other.txt", b"blocked")
    assert (denied.value.code, denied.value.effect) == ("denied", "none")
    with pytest.raises(StorageError):
        await store.stat(FAB["key"])


async def test_only_a_job_asks_whether_a_person_is_admitted(bindings):
    caps = HostCapabilities(Gate(), Capture(), SETTINGS, **bindings)

    def context(actor: Actor):
        return caps.context(
            ExecutionScope(ArtifactRef("lab", "d"), actor, "req-1", 10**9, "l")
        )

    job_context = context(Actor("worker", kind="batch"))
    found = await job_context.person("sam")
    assert found is not None and not found.roles_complete
    assert await job_context.person("nobody") is None
    with pytest.raises(PeopleError, match="permission_denied"):
        await context(Actor("sam")).person("sam")
