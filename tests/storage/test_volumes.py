"""What only the Volumes adapter does: profile, native faults, journal, credentials."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace

import pytest
from batten.databricks.volumes import (
    ActorAuthority,
    AppSource,
    FilesApi,
    FilesBounds,
    PersonSource,
    VolumeJournal,
    VolumesProvider,
    create_provider,
    sweep,
)
from batten.databricks.volumes.fake import FakeFilesApi, FakeResponse, Switches
from batten.storage import (
    Absent,
    Any,
    Digest,
    Limits,
    Matches,
    PartReceipt,
    StorageError,
)
from conftest import ASSUMED, ROOT, Clock, Grant


class Person(Grant):
    """A grant that also says who is acting."""

    def __init__(self, subject: str = "sam", kind: str = "person") -> None:
        super().__init__()
        self.subject, self.kind = subject, kind
        self.identity = f"{subject}/{kind}"


def make(
    fake: FakeFilesApi,
    limits: Limits,
    clock: Clock | None = None,
    assume: frozenset[str] = ASSUMED,
) -> VolumesProvider:
    return create_provider(
        AppSource(fake),
        ROOT,
        limits,
        clock=clock or Clock(),
        journal=VolumeJournal(ROOT),
        assume_features=assume,
    )


def puts(fake: FakeFilesApi) -> int:
    return sum(
        1 for r in fake.requests if r.method == "PUT" and r.path.startswith("files")
    )


class Refusing:
    """A `FilesApi` that answers some methods with a refusal, as a credential without rights."""

    def __init__(
        self, inner: FakeFilesApi, status: int, methods: frozenset[str] | None = None
    ) -> None:
        self._inner, self._status, self._methods = inner, status, methods
        self.bounds = inner.bounds

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float,
    ) -> FakeResponse:
        if self._methods is None or method in self._methods:
            return FakeResponse(self._status)
        return self._inner.request(
            method, path, query=query, headers=headers, body=body, timeout=timeout
        )


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def test_conditional_writes_are_not_claimed_until_a_workspace_proves_them(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits, assume=frozenset())
    await provider.prepare()
    assert {"create_only", "conditional_replace", "conditional_delete"}.isdisjoint(
        provider.profile.features
    )
    assert {
        "read_range",
        "conditional_read",
        "multipart_upload",
    } <= provider.profile.features
    assert provider.profile.concurrency_domain == "native"
    assert provider.profile.publication == "completion_only"
    assert "resumable_upload" not in provider.profile.features
    assert "atomic_publish" not in provider.profile.features
    store = provider.bind(Grant())
    with pytest.raises(StorageError) as refused:
        await store.write("k", b"x")
    assert (refused.value.code, refused.value.effect) == ("unsupported", "none")
    assert not fake.requests
    assert (await store.write("k", b"x", condition=Any())).info.size_bytes == 1
    await provider.aclose()


async def test_the_older_api_has_no_conditions_and_no_multipart(limits: Limits) -> None:
    fake = FakeFilesApi(FilesBounds("2.0", 16, 1 << 20, 10_000, 1000, 1 << 24))
    provider = make(fake, limits)
    assert provider.profile.features == {"read_range"}
    await provider.prepare()
    store = provider.bind(Grant())
    for call in (
        store.write("k", b"x", condition=Absent()),
        store.begin_upload("k", condition=Any()),
    ):
        with pytest.raises(StorageError) as refused:
            await call
        assert refused.value.code == "unsupported"
    await provider.aclose()


async def test_the_older_api_sends_no_etag_so_objects_carry_no_version(
    limits: Limits,
) -> None:
    fake = FakeFilesApi(
        FilesBounds("2.0", 16, 1 << 20, 10_000, 1000, 1 << 24),
        Switches(send_etag=False),
    )
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    written = await store.write("k", b"hello", condition=Any())
    assert (written.info.size_bytes, written.info.version) == (5, None)
    assert written.info.validator_kind is None
    seen = await store.stat("k")
    assert (seen.size_bytes, seen.version) == (5, None)
    async with store.open_read("k", offset=1, length=3) as read:
        assert b"".join([piece async for piece in read]) == b"ell"
    await provider.aclose()


async def test_limits_the_service_cannot_honor_are_refused_at_prepare(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    for bad in (
        replace(limits, max_parts=10_001),
        replace(limits, max_part_bytes=8),
        replace(limits, max_object_bytes=1 << 30),
    ):
        with pytest.raises(StorageError) as refused:
            await make(fake, bad).prepare()
        assert refused.value.code == "invalid_request"


async def test_a_server_that_ignores_range_is_never_a_whole_object_success(
    limits: Limits,
) -> None:
    fake = FakeFilesApi(switches=Switches(ignore_range=True))
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("k", b"0123456789")
    with pytest.raises(StorageError) as refused:
        async with store.open_read("k", offset=2, length=3) as stream:
            [c async for c in stream]
    assert refused.value.code == "io_failure"
    await provider.aclose()


async def test_a_broken_stream_resumes_where_it_stopped_pinned_to_the_etag(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    body = bytes(range(200))
    await store.write("big", body)
    fake.switches.fail_after_bytes = 64
    async with store.open_read("big") as stream:
        assert b"".join([c async for c in stream]) == body
    resumed = [
        r
        for r in fake.requests
        if r.headers.get("range", "").startswith("bytes=") and "if-match" in r.headers
    ]
    assert resumed and resumed[0].headers["range"] == "bytes=64-199"
    await provider.aclose()


async def test_a_resume_on_a_changed_object_fails_and_retracts_nothing(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("big", bytes(200))
    fake.switches.fail_after_bytes = 64
    seen = bytearray()
    with pytest.raises(StorageError) as changed:
        async with store.open_read("big") as stream:
            async for chunk in stream:
                seen += chunk
                if len(seen) == 32:
                    await store.write("big", b"replaced", condition=Any())
    assert changed.value.code == "precondition_failed"
    assert len(seen) >= 32
    await provider.aclose()


async def test_a_lost_response_after_commit_is_unknown_and_never_retried(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("warm", b"x")  # makes the parent directory
    before = puts(fake)
    fake.switches.drop_response_after_commit = 1
    with pytest.raises(StorageError) as lost:
        await store.write("k", b"body")
    assert (lost.value.code, lost.value.effect) == ("timeout", "unknown")
    assert puts(fake) - before == 1  # exactly one object PUT: no retry
    assert (await store.stat("k")).size_bytes == 4
    await provider.aclose()


async def test_a_busy_service_is_bounded_and_unavailable(limits: Limits) -> None:
    fake = FakeFilesApi(switches=Switches(rate_limit_after=0))
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    with pytest.raises(StorageError) as busy:
        await store.stat("k")
    assert (busy.value.code, busy.value.effect) == ("unavailable", "none")
    assert len(fake.requests) == limits.max_retry_attempts + 1
    with pytest.raises(StorageError) as write:
        await store.write("k", b"x", condition=Any())
    assert write.value.code == "unavailable"
    await provider.aclose()


async def test_a_body_larger_than_a_part_is_staged_digest_checked_then_published(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    body = b"x" * 3000
    right = Digest("sha256", hashlib.sha256(body).hexdigest())
    wrong = Digest("sha256", hashlib.sha256(b"other").hexdigest())
    with pytest.raises(StorageError) as mismatch:
        await store.write(
            "big", chunks(body[:1500], body[1500:]), expected_digest=wrong
        )
    assert (mismatch.value.code, mismatch.value.effect) == (
        "integrity_mismatch",
        "none",
    )
    assert not fake.uploads and ("Volumes",) not in fake.files
    receipt = await store.write(
        "big", chunks(body[:1500], body[1500:]), expected_digest=right
    )
    assert receipt.info.size_bytes == 3000 and not fake.uploads
    assert (await store.stat("big")).size_bytes == 3000
    assert not [p for p in fake.files if ".batten-uploads" in p]
    await provider.aclose()


async def test_an_oversized_stream_is_refused_without_a_native_effect(
    limits: Limits,
) -> None:
    fake = FakeFilesApi(switches=Switches(no_multipart=False))
    provider = make(fake, replace(limits, max_object_bytes=2000))
    await provider.prepare()
    store = provider.bind(Grant())
    with pytest.raises(StorageError) as big:
        await store.write("big", chunks(b"x" * 1500, b"x" * 1500))
    assert big.value.code == "limit_exceeded" and not fake.uploads and not fake.files
    await provider.aclose()


async def test_an_upload_dies_with_the_process_and_names_nothing_on_restart(
    limits: Limits,
) -> None:
    fake, clock = FakeFilesApi(), Clock()
    first = make(fake, limits, clock)
    await first.prepare()
    session = await first.bind(Grant()).begin_upload("pending")
    await first.aclose()
    second = make(fake, limits, clock)
    await second.prepare()
    with pytest.raises(StorageError) as gone:
        await second.bind(Grant()).upload_status(session.upload)
    assert gone.value.code == "upload_invalid"
    assert "resumable_upload" not in second.profile.features
    await second.aclose()


async def test_an_expired_upload_is_refused_and_aborted_natively(
    limits: Limits,
) -> None:
    fake, clock = FakeFilesApi(), Clock()
    provider = make(fake, limits, clock)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("late")
    part = await store.write_part(session.upload, 1, b"x")
    clock.now += limits.upload_ttl_seconds + 1
    assert (await store.upload_status(session.upload)).state == "expired"
    with pytest.raises(StorageError) as late:
        await store.complete_upload(session.upload, [part])
    assert late.value.code == "upload_expired"
    assert not fake.uploads
    await provider.aclose()


async def test_two_concurrent_writes_of_one_part_number_refuse_with_a_conflict(
    limits: Limits,
) -> None:
    fake = FakeFilesApi(switches=Switches(latency=0.05))
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("contended")

    written: list[PartReceipt] = []

    async def attempt(body: bytes) -> str:
        try:
            receipt = await store.write_part(session.upload, 1, body)
            assert receipt.part_number == 1
            written.append(receipt)
            return "written"
        except StorageError as error:
            return error.code

    results = await asyncio.gather(attempt(b"x" * 20), attempt(b"y" * 20))
    assert sorted(results) == ["upload_conflict", "written"]
    parts = [
        r
        for r in fake.requests
        if r.method == "PUT" and r.query.get("part_number") == "1"
    ]
    assert len(parts) == 1  # the loser sent nothing natively
    done = await store.complete_upload(session.upload, written)
    assert done.info.size_bytes == 20
    await provider.aclose()


async def test_an_operator_sweep_aborts_what_a_crash_orphaned(limits: Limits) -> None:
    fake, clock = FakeFilesApi(), Clock()
    first = make(fake, limits, clock)
    await first.prepare()
    store = first.bind(Grant())
    old = await store.begin_upload("old")
    await store.write_part(old.upload, 1, b"x")
    clock.now += limits.upload_ttl_seconds - 10
    await store.begin_upload("young")
    await first.aclose()  # a crash: two native uploads, no process left to abort them
    assert len(fake.uploads) == 2
    clock.now += 20
    dry = sweep(fake, ROOT, clock(), dry_run=True)
    assert (dry.aborted, dry.waiting, len(fake.uploads)) == (1, 1, 2)
    done = sweep(fake, ROOT, clock())
    assert (done.aborted, done.waiting, done.failed) == (1, 1, ())
    assert len(fake.uploads) == 1
    clock.now += limits.upload_ttl_seconds
    assert sweep(fake, ROOT, clock()).aborted == 1 and not fake.uploads
    assert not [p for p in fake.files if ".batten-uploads" in p]


async def test_a_sweep_keeps_and_names_a_record_it_may_not_abort(
    limits: Limits,
) -> None:
    fake, clock = FakeFilesApi(), Clock()
    provider = make(fake, limits, clock)
    await provider.prepare()
    await provider.bind(Grant()).begin_upload("theirs")
    await provider.aclose()
    clock.now += limits.upload_ttl_seconds + 1

    report = sweep(Refusing(fake, 403, frozenset({"POST"})), ROOT, clock())
    assert report.aborted == 0 and len(report.failed) == 1
    assert len(fake.uploads) == 1


async def test_the_journal_directory_is_not_a_key_and_not_listed(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    await store.begin_upload("pending")
    with pytest.raises(StorageError) as reserved:
        await store.write(".batten-uploads/x", b"x", condition=Any())
    assert reserved.value.code == "invalid_key"
    page = await store.list(limit=2)
    assert page.items == () and page.common_prefixes == ()
    await provider.aclose()


async def test_background_work_has_no_person_and_is_refused_before_any_request(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    asked: list[str] = []

    async def api_for(subject: str) -> FakeFilesApi:
        asked.append(subject)
        return fake

    provider = create_provider(
        PersonSource(fake.bounds, api_for), ROOT, limits, assume_features=ASSUMED
    )
    await provider.prepare()
    for grant in (Person(kind="batch"), Person(kind="service"), Grant()):
        store = provider.bind(grant)
        with pytest.raises(StorageError) as refused:
            await store.write("k", b"x", condition=Any())
        assert (refused.value.code, refused.value.effect) == ("denied", "none")
    assert not fake.requests and not asked
    sam = provider.bind(Person("sam"))
    await sam.write("k", b"x", condition=Any())
    assert asked == ["sam"] and isinstance(Person(), ActorAuthority)
    await provider.aclose()


async def test_an_upload_outlives_a_forwarded_token_and_continues_with_a_fresh_one(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    live = {"token": True}

    async def api_for(subject: str) -> FilesApi:
        return fake if live["token"] else Refusing(fake, 401)

    provider = create_provider(
        PersonSource(fake.bounds, api_for), ROOT, limits, assume_features=ASSUMED
    )
    await provider.prepare()
    grant = Person("sam")
    session = await provider.bind(grant).begin_upload("long")
    live["token"] = False
    with pytest.raises(StorageError) as expired:
        await provider.bind(grant).write_part(session.upload, 1, b"x" * 20)
    assert expired.value.code == "denied"
    live["token"] = True
    again = provider.bind(grant)
    part = await again.write_part(session.upload, 1, b"x" * 20)
    done = await again.complete_upload(session.upload, [part])
    assert done.info.size_bytes == 20
    other = provider.bind(Person("kim"))
    with pytest.raises(StorageError) as taken:
        await other.upload_status(session.upload)
    assert taken.value.code == "denied"
    await provider.aclose()


async def test_closing_a_store_cancels_its_work_and_denies_what_follows(
    limits: Limits,
) -> None:
    fake = FakeFilesApi(switches=Switches(latency=0.2))
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    task = asyncio.ensure_future(store.write("slow", b"x", condition=Any()))
    await asyncio.sleep(0.05)
    await store.aclose()
    with pytest.raises((StorageError, asyncio.CancelledError)):
        await task
    with pytest.raises(StorageError) as closed:
        await store.stat("slow")
    assert closed.value.code == "denied"
    await provider.aclose()


async def test_matches_tokens_do_not_cross_keys(limits: Limits) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    first = await store.write("a", b"x")
    await store.write("b", b"x")
    with pytest.raises(StorageError) as crossed:
        await store.write("b", b"y", condition=Matches(first.info.version))
    assert crossed.value.code == "precondition_failed"
    await provider.aclose()
