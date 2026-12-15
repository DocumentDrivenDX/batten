"""Single-use upload and download tokens over a real Host and a local object store."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from batten.asgi import TransferLimits, Transfers, TransferTicket
from batten.contracts import Actor, OperationCall
from batten.storage import StorageError
from transfer_lab import BODY, Lab, Reply, running, send


@pytest.fixture
async def lab(tmp_path: Path) -> AsyncIterator[Lab]:
    async with running(tmp_path, Transfers()) as built:
        yield built


async def test_an_upload_then_a_download_moves_the_same_bytes(lab: Lab) -> None:
    alex = lab.login("alex")
    big = BODY * 10_000  # over max_body_bytes and over one storage chunk
    token = await lab.token(alex, "attach", size=len(big))
    reply = await lab.put(alex, token, big[:7], big[7:])
    assert (reply.status, reply.json()) == (
        200,
        {"status": "succeeded", "size_bytes": len(big)},
    )
    got = await lab.get(alex, await lab.token(alex, "fetch"))
    assert (got.status, got.body) == (200, big)
    assert got.headers["content-length"] == str(len(big))


async def test_a_download_can_never_run_as_a_page(lab: Lab) -> None:
    alex = lab.login("alex")
    await lab.stored(alex)
    headers = (await lab.get(alex, await lab.token(alex, "fetch"))).headers
    assert headers["content-type"] == "text/html"
    assert headers["content-disposition"] == (
        "attachment; filename*=UTF-8''q%221%C3%A9.html"
    )
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "no-store"


async def test_two_requests_racing_on_one_token_give_one_transfer(lab: Lab) -> None:
    alex = lab.login("alex")
    token = await lab.token(alex, "attach", size=len(BODY))
    replies = await asyncio.gather(*(lab.put(alex, token, BODY) for _ in range(5)))
    assert sorted(r.status for r in replies) == [200, 403, 403, 403, 403]
    assert (await lab.get(alex, token)).status == 403


async def test_a_token_is_for_one_person_session_and_direction(lab: Lab) -> None:
    alex, blake, other = lab.login("alex"), lab.login("blake"), lab.login("alex")
    for cookie in (blake, other):
        token = await lab.token(alex, "attach", size=len(BODY))
        assert (await lab.put(cookie, token, BODY)).status == 403
        assert (await lab.put(alex, token, BODY)).status == 403  # spent by the attempt
    token = await lab.token(alex, "attach", size=len(BODY))
    assert (await lab.get(alex, token)).status == 403
    assert lab.blobs() == 0
    assert ("blake", "transfer:attach", "denied") in {
        (who, what, how) for who, what, _, how in lab.log.frames
    }


async def test_access_is_checked_again_when_the_token_is_used(lab: Lab) -> None:
    alex = lab.login("alex")
    token = await lab.token(alex, "attach", size=len(BODY))
    lab.people.lost = frozenset({"attach"})
    assert (await lab.put(alex, token, BODY)).status == 403
    token = await lab.token(alex, "fetch")
    lab.people.revoke("alex")
    assert (await lab.get(alex, token)).status == 403
    assert lab.blobs() == 0


async def test_an_expired_token_is_refused(tmp_path: Path) -> None:
    async with running(tmp_path, Transfers(ttl_seconds=0.01)) as lab:
        alex = lab.login("alex")
        token = await lab.token(alex, "attach", size=len(BODY))
        await asyncio.sleep(0.02)
        assert (await lab.put(alex, token, BODY)).status == 403


@pytest.mark.parametrize("parts", [(BODY, b"x"), (BODY[:-1],), ()])
async def test_a_wrong_size_stores_nothing(lab: Lab, parts: tuple[bytes, ...]) -> None:
    alex = lab.login("alex")
    token = await lab.token(alex, "attach", size=len(BODY))
    assert (await lab.put(alex, token, *parts)).status == 400
    assert lab.blobs() == 0


async def test_another_media_type_is_refused(lab: Lab) -> None:
    alex = lab.login("alex")
    token = await lab.token(alex, "attach", size=len(BODY))
    assert (await lab.put(alex, token, BODY, media="image/png")).status == 400
    assert lab.blobs() == 0


async def test_a_refused_attempt_is_audited_with_the_status_it_answers(
    lab: Lab,
) -> None:
    alex = lab.login("alex")

    async def wrong_type() -> Reply:
        token = await lab.token(alex, "attach", size=len(BODY))
        return await lab.put(alex, token, BODY, media="image/png")

    async def no_scope() -> Reply:
        token = await lab.token(alex, "attach", size=len(BODY))
        held = [await lab.host.open_scope(Actor("alex"), f"held-{n}") for n in range(4)]
        try:
            return await lab.put(alex, token, BODY)
        finally:
            for scope in held:
                await lab.host.close_scope(scope)

    for attempt, http, status, code in (
        (wrong_type, 400, "invalid", "media_type"),
        (no_scope, 503, "unavailable", "limit_exceeded"),
    ):
        lab.log.frames.clear()
        reply = await attempt()
        assert (reply.status, reply.json()) == (http, {"status": status, "code": code})
        frames = [f[3] for f in lab.log.frames if f[1] == "transfer:attach"]
        assert frames == [status] and lab.log.codes[-1] == code
        lab.log.failing = "transfer:attach"
        reply = await attempt()
        assert (reply.status, reply.json()["code"]) == (503, "capture_unavailable")
        lab.log.failing = ""
    assert lab.blobs() == 0


async def test_operations_and_transfers_share_one_limit_on_refusal_frames(
    lab: Lab,
) -> None:
    alex = lab.login("alex")
    for _ in range(8):
        for cookie, other in (("none", {}), (alex, {"x-batten-actor": "blake"})):
            for method, path in (
                ("POST", "/api/operations/fetch"),
                ("POST", "/api/transfers"),
                ("PUT", "/api/transfers"),
            ):
                headers = {
                    "cookie": f"batten_local={cookie}",
                    "content-type": "application/json",
                    **other,
                }
                reply = await send(
                    lab.app, method, path, b'{"inputs": {}}', headers=headers
                )
                assert reply.status == (409 if other else 403)
    refused = [f[3] for f in lab.log.frames if f[1] == "identity:refused"]
    assert sorted(refused) == ["actor_changed"] * 10 + ["no_session"] * 10


async def test_an_existing_object_is_not_replaced(lab: Lab) -> None:
    alex = lab.login("alex")
    await lab.stored(alex)
    token = await lab.token(alex, "attach", size=3)
    assert (await lab.put(alex, token, b"new")).status == 409
    assert (await lab.get(alex, await lab.token(alex, "fetch"))).body == BODY


async def test_an_assigned_object_cannot_be_put_there_first(lab: Lab) -> None:
    """Knowing the id before the upload arrives lets nobody create the object."""
    alex = lab.login("alex")
    sent = await lab.issued(alex, "attach_new", size=len(BODY))
    object_id = str(sent["id"])
    assert re.fullmatch(r"[0-9a-f]{32}", object_id)
    for key in (f".batten-assigned/{object_id}", f"a/.batten-assigned/{object_id}"):
        token = await lab.token(alex, "attach", size=3, key=key)
        assert (await lab.put(alex, token, b"bad")).status == 403
    token = await lab.token(alex, "attach", size=3, key=object_id)
    assert (await lab.put(alex, token, b"bad")).status == 200  # another object
    assert (await lab.put(alex, str(sent["token"]), BODY)).status == 200
    assert (await lab.put(alex, str(sent["token"]), BODY)).status == 403
    async with scoped(lab, "alex") as call:
        token = await lab.transfers.download_assigned(
            replace(call, operation="fetch"),
            resource="attachments",
            object_id=object_id,
            media_type="text/html",
            filename="a.html",
        )
        with pytest.raises(StorageError, match="invalid_key"):
            await lab.transfers.download_assigned(
                call,
                resource="attachments",
                object_id="../doc",
                media_type="text/html",
                filename="a.html",
            )
    # `scoped` uses a session of its own, so only its own endpoint call could spend it.
    ticket = await lab.transfers.take(token)
    assert ticket is not None and (ticket.key, ticket.assigned) == (object_id, True)


async def test_a_missing_object_is_not_found(lab: Lab) -> None:
    alex = lab.login("alex")
    assert (await lab.get(alex, await lab.token(alex, "fetch"))).status == 404


async def test_a_dropped_upload_stores_nothing_and_frees_its_scope(lab: Lab) -> None:
    alex = lab.login("alex")
    for _ in range(6):  # more than the host's scopes and the store's transfers
        token = await lab.token(alex, "attach", size=len(BODY))
        await lab.put(alex, token, BODY[:4], disconnect=True)
    assert lab.blobs() == 0
    await lab.stored(alex)


async def test_a_dropped_download_frees_its_scope_and_its_store(lab: Lab) -> None:
    alex = lab.login("alex")
    await lab.stored(alex)
    for _ in range(6):
        headers = {
            "cookie": f"batten_local={alex}",
            "x-batten-transfer": await lab.token(alex, "fetch"),
        }
        await send(lab.app, "POST", "/api/transfers", headers=headers, disconnect=True)
    assert (await lab.get(alex, await lab.token(alex, "fetch"))).body == BODY


async def test_a_stalled_upload_ends_at_the_operation_limit(tmp_path: Path) -> None:
    async with running(tmp_path, Transfers(), timeout=0.5) as lab:
        alex = lab.login("alex")
        token = await lab.token(alex, "attach", size=len(BODY))
        reply = await lab.put(alex, token, BODY[:4], stall=True)
        assert (reply.status, reply.json()["code"]) == (202, "timeout")
        assert lab.blobs() == 0


async def test_the_origin_session_and_page_actor_are_checked_first(lab: Lab) -> None:
    alex = lab.login("alex")
    await lab.stored(alex)
    token = await lab.token(alex, "fetch")
    foreign = await lab.get(alex, token, origin="http://example.com")
    assert foreign.status == 403
    assert (await lab.get("none", token)).status == 403
    assert (await lab.get(alex, token, **{"x-batten-actor": "blake"})).status == 409
    refused = [f for f in lab.log.frames if f[1] == "identity:refused"]
    assert [(f[0], f[3]) for f in refused] == [
        ("unauthenticated", "no_session"),
        ("alex", "actor_changed"),
    ]
    assert (await lab.get(alex, token)).body == BODY


async def test_audit_names_the_transfer_and_never_the_token_or_key(lab: Lab) -> None:
    alex = lab.login("alex")
    token = await lab.token(alex, "attach", size=len(BODY))
    await lab.put(alex, token, BODY)
    started = [f for f in lab.log.frames if f[1] == "transfer:attach"]
    stored = [f for f in lab.log.frames if f[1] == "storage:write:attachments"]
    assert [f[3] for f in started] == ["started"]
    assert started[0][2] == stored[0][2]  # one request id joins them
    assert token not in repr(lab.log.frames) and "'doc'" not in repr(lab.log.frames)


async def test_no_audit_means_no_transfer(lab: Lab) -> None:
    alex = lab.login("alex")
    token = await lab.token(alex, "attach", size=len(BODY))
    lab.log.failing = "transfer:attach"
    assert (await lab.put(alex, token, BODY)).status == 503
    assert lab.blobs() == 0


async def test_issuing_a_token_is_recorded_before_the_token_exists(lab: Lab) -> None:
    alex = lab.login("alex")
    await lab.token(alex, "attach", size=1)
    issued = [f[3] for f in lab.log.frames if f[1] == "transfer:issue:attach"]
    assert issued == ["started", "succeeded"]
    lab.log.failing = "transfer:issue:"
    reply = await send(
        lab.app,
        "POST",
        "/api/operations/attach",
        b'{"inputs": {"size": 1}}',
        headers={"cookie": f"batten_local={alex}", "content-type": "application/json"},
    )
    assert reply.status == 202 and "token" not in str(reply.json())
    assert len(lab.transfers._tokens._held) == 1  # ty: ignore[missing-attribute]


class Down:
    """A token store that cannot answer."""

    async def add(
        self, token: str, ticket: TransferTicket, limits: TransferLimits
    ) -> bool:
        raise StorageError("unavailable")

    async def take(self, token: str) -> None:
        raise StorageError("unavailable")


async def test_a_token_store_that_is_down_moves_nothing_and_is_recorded(
    lab: Lab,
) -> None:
    alex = lab.login("alex")
    token = await lab.token(alex, "attach", size=len(BODY))
    lab.transfers.bind(lab.host, Down())
    reply = await lab.put(alex, token, BODY)
    assert (reply.status, reply.json()["status"]) == (503, "unavailable")
    async with scoped(lab, "alex") as call:
        with pytest.raises(StorageError, match="unavailable"):
            await issue(lab.transfers, call)
    recorded = [f[1:] for f in lab.log.frames if f[3] == "unavailable"]
    assert [f[0] for f in recorded] == ["transfer:unknown", "transfer:issue:attach"]
    assert lab.blobs() == 0


@asynccontextmanager
async def scoped(lab: Lab, subject: str) -> AsyncGenerator[OperationCall]:
    actor = Actor(subject, "cookie")
    scope = await lab.host.open_scope(actor, "req")
    try:
        yield OperationCall("attach", {}, actor, scope=scope)
    finally:
        await lab.host.close_scope(scope)


async def issue(
    transfers: Transfers,
    call: OperationCall,
    size: int = 1,
    media: str = "text/plain",
) -> str:
    return await transfers.upload(
        call, resource="r", key="k", size_bytes=size, media_type=media
    )


async def test_tokens_are_issued_only_for_bounded_live_scoped_calls(
    tmp_path: Path,
) -> None:
    transfers = Transfers(max_pending=3, max_pending_per_person=2)
    async with running(tmp_path, transfers) as lab, scoped(lab, "alex") as call:
        scope = call.scope
        assert scope is not None
        for bad in (
            replace(call, scope=None),
            replace(call, actor=Actor("alex")),
            replace(call, actor=Actor("alex", "cookie", "batch")),
            replace(call, actor=Actor("blake", "cookie")),  # not the scope's person
            replace(call, operation="undeclared"),
            replace(call, scope=replace(scope)),  # not a lease the host gave out
        ):
            with pytest.raises(ValueError, match="signed-in"):
                await issue(transfers, bad)
        for size, media in ((-1, "text/plain"), (True, "text/plain"), (1, "text")):
            with pytest.raises(ValueError):
                await issue(transfers, call, size, media)
        for name in ("", "a\r\nb", "x" * 256):
            with pytest.raises(ValueError):
                await transfers.download(
                    call, resource="r", key="k", media_type="text/plain", filename=name
                )
        await issue(transfers, call)
        await issue(transfers, call)
        with pytest.raises(RuntimeError, match="too many"):
            await issue(transfers, call)
        async with scoped(lab, "blake") as other:
            await issue(transfers, other)
        async with scoped(lab, "casey") as other:
            with pytest.raises(RuntimeError, match="too many"):
                await issue(transfers, other)
    with pytest.raises(ValueError, match="signed-in"):
        await issue(transfers, call)  # its scope has closed


async def test_transfers_that_no_host_serves_issue_nothing(lab: Lab) -> None:
    async with scoped(lab, "alex") as call:
        with pytest.raises(RuntimeError, match="no host"):
            await issue(Transfers(), call)
