"""One conformance suite, every provider kind: what CONTRACT-006 promises either way."""

from __future__ import annotations

import asyncio
import hashlib

import pytest
from batten.storage import (
    Absent,
    Any,
    Digest,
    Matches,
    ObjectStore,
    ReadCondition,
    StorageError,
)
from conftest import Kit


def store_of(kit: Kit) -> ObjectStore:
    return kit.provider.bind(kit.grant)


async def read_all(
    store: ObjectStore,
    key: str,
    *,
    offset: int = 0,
    length: int | None = None,
    condition: ReadCondition = Any(),
) -> bytes:
    async with store.open_read(
        key, offset=offset, length=length, condition=condition
    ) as stream:
        return b"".join([chunk async for chunk in stream])


async def test_a_second_create_loses_and_changes_nothing(kit: Kit) -> None:
    store = store_of(kit)
    await store.write("reviews/demo.txt", b"first")
    with pytest.raises(StorageError) as taken:
        await store.write("reviews/demo.txt", b"second", condition=Absent())
    assert (taken.value.code, taken.value.effect) == ("precondition_failed", "none")
    assert await read_all(store, "reviews/demo.txt") == b"first"


async def test_two_concurrent_creates_have_one_winner(kit: Kit) -> None:
    store = store_of(kit)

    async def attempt(body: bytes) -> str:
        try:
            await store.write("race", body, condition=Absent())
            return "complete"
        except StorageError as error:
            return error.code

    results = await asyncio.gather(attempt(b"a"), attempt(b"b"))
    assert sorted(results) == ["complete", "precondition_failed"]


async def test_matches_never_creates(kit: Kit) -> None:
    store = store_of(kit)
    seen = await store.write("known", b"v1")
    await store.delete("known")
    with pytest.raises(StorageError) as write:
        await store.write("known", b"v2", condition=Matches(seen.info.version))
    with pytest.raises(StorageError) as delete:
        await store.delete("known", condition=Matches(seen.info.version))
    assert write.value.code == delete.value.code == "precondition_failed"
    with pytest.raises(StorageError) as stat:
        await store.stat("known")
    assert stat.value.code == "not_found"


async def test_a_replace_needs_the_version_just_read(kit: Kit) -> None:
    store = store_of(kit)
    first = await store.write("doc", b"one")
    second = await store.write("doc", b"two", condition=Matches(first.info.version))
    with pytest.raises(StorageError) as stale:
        await store.write("doc", b"three", condition=Matches(first.info.version))
    assert stale.value.code == "precondition_failed"
    assert (await store.stat("doc")).version == second.info.version
    assert (
        await store.delete("doc", condition=Matches(second.info.version))
    ).outcome == "deleted"
    assert (await store.delete("doc")).outcome == "absent"


async def test_range_edges(kit: Kit) -> None:
    store = store_of(kit)
    await store.write("range", b"0123456789")
    assert await read_all(store, "range", offset=2, length=3) == b"234"
    assert await read_all(store, "range", offset=7) == b"789"
    assert await read_all(store, "range", offset=4, length=0) == b""
    assert await read_all(store, "range", offset=10) == b""
    with pytest.raises(StorageError) as beyond:
        await read_all(store, "range", offset=11)
    assert beyond.value.code == "range_not_satisfiable"
    await store.write("empty", b"")
    assert await read_all(store, "empty") == b""


async def test_a_pinned_read_refuses_a_changed_object(kit: Kit) -> None:
    store = store_of(kit)
    first = await store.write("pinned", b"old")
    await store.write("pinned", b"new", condition=Any())
    with pytest.raises(StorageError) as changed:
        await read_all(store, "pinned", condition=Matches(first.info.version))
    assert changed.value.code == "precondition_failed"


async def test_a_wrong_digest_publishes_nothing(kit: Kit) -> None:
    store = store_of(kit)
    wrong = Digest("sha256", hashlib.sha256(b"other").hexdigest())
    with pytest.raises(StorageError) as refused:
        await store.write("checked", b"body", expected_digest=wrong)
    assert (refused.value.code, refused.value.effect) == ("integrity_mismatch", "none")
    with pytest.raises(StorageError) as absent:
        await store.stat("checked")
    assert absent.value.code == "not_found"
    right = Digest("sha256", hashlib.sha256(b"body").hexdigest())
    receipt = await store.write("checked", b"body", expected_digest=right)
    assert receipt.verification is not None and receipt.verification.digest == right


async def test_authority_is_asked_before_anything_is_revealed(kit: Kit) -> None:
    store = store_of(kit)
    await store.write("hidden", b"x")
    kit.grant.hidden.add("hidden")
    for call in (store.stat("hidden"), store.delete("hidden")):
        with pytest.raises(StorageError) as denied:
            await call
        assert (denied.value.code, denied.value.effect) == ("denied", "none")


async def test_keys_are_exact_and_refused_before_any_request(kit: Kit) -> None:
    store = store_of(kit)
    before = len(kit.fake.requests) if kit.fake else 0
    for bad in ("", "/lead", "trail/", "a//b", "a/../b", "a/./b", "a\\b"):
        with pytest.raises(StorageError) as refused:
            await store.stat(bad)
        assert refused.value.code == "invalid_key"
    assert (len(kit.fake.requests) if kit.fake else 0) == before
    for key in ("with space.txt", "100%.txt", "a%2Fb", "a/b", "hash#tag", "q?mark"):
        await store.write(key, key.encode())
    for key in ("with space.txt", "100%.txt", "a%2Fb", "a/b", "hash#tag", "q?mark"):
        assert await read_all(store, key) == key.encode()


async def drain(
    store: ObjectStore, prefix: str = "", recursive: bool = False
) -> tuple[list[str], list[str]]:
    keys: list[str] = []
    prefixes: list[str] = []
    cursor = None
    while True:
        page = await store.list(
            prefix=prefix, recursive=recursive, cursor=cursor, limit=2
        )
        keys += [item.key for item in page.items]
        prefixes += list(page.common_prefixes)
        if (cursor := page.next_cursor) is None:
            return sorted(keys), sorted(prefixes)


async def test_listing_pages_shallow_and_recursive(kit: Kit) -> None:
    store = store_of(kit)
    for key in ("a", "b", "c", "folder/d", "folder/deep/e"):
        await store.write(key, b"x")
    assert await drain(store) == (["a", "b", "c"], ["folder/"])
    keys, prefixes = await drain(store, prefix="folder/", recursive=True)
    assert (keys, prefixes) == (["folder/d", "folder/deep/e"], [])
    assert await drain(store, prefix="nothing/") == ([], [])
    with pytest.raises(StorageError) as bad:
        await store.list(prefix="folder", limit=2)
    assert bad.value.code == "invalid_key"


async def test_hidden_entries_never_appear_in_a_listing(kit: Kit) -> None:
    store = store_of(kit)
    for key in ("a", "b", "c"):
        await store.write(key, b"x")
    kit.grant.hidden.add("b")
    assert (await drain(store))[0] == ["a", "c"]


async def test_a_cursor_is_for_its_owner_and_options_only(kit: Kit) -> None:
    store = store_of(kit)
    for key in ("a", "b", "c"):
        await store.write(key, b"x")
    page = await store.list(limit=1)
    assert page.next_cursor is not None
    with pytest.raises(StorageError) as other:
        await store.list(cursor=page.next_cursor, limit=2)
    assert other.value.code == "cursor_invalid"
    restarted = (await kit.restart()).bind(kit.grant)
    with pytest.raises(StorageError) as gone:
        await restarted.list(cursor=page.next_cursor, limit=1)
    assert gone.value.code == "cursor_invalid"


async def test_a_multipart_upload_is_assembled_by_manifest(kit: Kit) -> None:
    store = store_of(kit)
    session = await store.begin_upload("assembled")
    second = await store.write_part(session.upload, 2, b"world")
    first = await store.write_part(session.upload, 1, b"hello " * 3)
    with pytest.raises(StorageError) as order:
        await store.complete_upload(session.upload, [second, first])
    assert order.value.code == "upload_conflict"
    page = await store.list_parts(session.upload, limit=2)
    assert [p.part_number for p in page.items] == [1, 2]
    done = await store.complete_upload(session.upload, [first, second])
    assert await store.complete_upload(session.upload, [first, second]) == done
    assert (await store.abort_upload(session.upload)).outcome == "already_complete"
    assert await read_all(store, "assembled") == b"hello hello hello world"


async def test_an_abort_publishes_nothing_and_is_repeatable(kit: Kit) -> None:
    store = store_of(kit)
    session = await store.begin_upload("never")
    await store.write_part(session.upload, 1, b"private")
    assert (await store.abort_upload(session.upload)).outcome == "aborted"
    assert (await store.abort_upload(session.upload)).outcome == "already_aborted"
    assert (await store.upload_status(session.upload)).state == "aborted"
    with pytest.raises(StorageError) as absent:
        await store.stat("never")
    assert absent.value.code == "not_found"


async def test_an_upload_belongs_to_the_identity_that_began_it(kit: Kit) -> None:
    store = store_of(kit)
    session = await store.begin_upload("mine")
    kit.grant.identity = "someone-else"
    with pytest.raises(StorageError) as taken:
        await store_of(kit).upload_status(session.upload)
    assert taken.value.code == "denied"
    kit.grant.identity = "fabricated-actor/app/resource/profile"
