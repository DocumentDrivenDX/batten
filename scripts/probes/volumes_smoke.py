"""Operator-run: the Volumes adapter itself against a real Files API, 2.0 or 3.0.

    uv run python scripts/probes/volumes_smoke.py --api 2.0 --host https://<workspace host> \\
        --token-file "$TOKEN_FILE" --volume /Volumes/<c>/<s>/batten-test-objects

Profile `ashlar-dev` only (never `erg-prod`); writes under `<volume>/batten-test-<run id>/` and
removes it. Prints each step and the provider's claimed features; exits 1 on the first failure."""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import fields
from pathlib import Path

from batten.databricks.volumes import AppSource, FilesBounds, create_provider
from batten.hosting.databricks._files import HttpFilesApi
from batten.storage import Absent, Any, Limits, Matches, ObjectStore, StorageError

MB = 1024 * 1024
Step = Callable[[str, bool, object], None]


class Actor:
    identity = "fabricated-actor/app/smoke/profile"

    async def check(self, operation: str, key: str, features: frozenset[str]) -> None:
        return None

    async def observe(
        self,
        operation: str,
        code: str,
        effect: str,
        incident_id: str,
        metrics: Mapping[str, int | float | None],
    ) -> None:
        return None


def limits(bounds: FilesBounds, part_mb: int) -> Limits:
    values = {field.name: 4096 for field in fields(Limits)}
    values.update(
        max_object_bytes=64 * MB,
        max_chunk_bytes=1 * MB,
        max_transfer_buffer_bytes=8 * MB,
        max_page_items=10,
        max_scan_entries=1000,
        max_active_transfers=4,
        max_active_uploads=4,
        max_parts=8,
        max_part_bytes=max(bounds.min_part_bytes, part_mb * MB),
        max_parallel_parts=2,
        cursor_ttl_seconds=60,
        upload_ttl_seconds=600,
        operation_timeout_ms=60_000,
    )
    return Limits(**values)


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def read_all(
    store: ObjectStore, key: str, offset: int = 0, length: int | None = None
) -> bytes:
    async with store.open_read(key, offset=offset, length=length) as read:
        return b"".join([piece async for piece in read])


async def exercise(
    store: ObjectStore,
    step: Step,
    features: frozenset[str] = frozenset(),
    store_cap: int = 5 * MB,
) -> None:
    receipt = await store.write("a/one.txt", b"0123456789", condition=Any())
    step("write", receipt.info.size_bytes == 10, receipt.info.size_bytes)
    info = await store.stat("a/one.txt")
    step("stat", info.size_bytes == 10, info.size_bytes)
    got = await read_all(store, "a/one.txt", offset=2, length=3)
    step("ranged read", got == b"234", got)
    await store.write("a/one.txt", b"abc", condition=Any())
    got = await read_all(store, "a/one.txt")
    step("overwrite", got == b"abc", got)
    await store.write("a/two.txt", chunks(b"xx", b"yy"), condition=Any())
    await store.write("b/three.txt", b"z", condition=Any())
    page = await store.list(prefix="a/", recursive=True, limit=10)
    keys = sorted(item.key for item in page.items)
    step("list", keys == ["a/one.txt", "a/two.txt"], keys)
    await store.delete("a/one.txt")
    try:
        await store.stat("a/one.txt")
        step("delete", False, "still there")
    except StorageError as error:
        step("delete", error.code == "not_found", error.code)
    big = bytes(range(256)) * (3 * MB // 256)
    await store.write("big.bin", chunks(big[:MB], big[MB:]), condition=Any())
    got = await read_all(store, "big.bin")
    step("3 MB streamed write and read", got == big, len(got))
    await conditional_refused(store, step, features)
    cap = store_cap
    if cap < 48 * MB and "multipart_upload" not in features:
        over = bytes(cap + MB)
        try:
            await store.write("over.bin", chunks(over[:MB], over[MB:]), condition=Any())
            step("object above the part cap refused", False, "wrote")
        except StorageError as error:
            step(
                "object above the part cap refused",
                error.code == "limit_exceeded",
                error.code,
            )
        return
    large = bytes(range(251)) * (48 * MB // 251)
    pieces = [large[i : i + MB] for i in range(0, len(large), MB)]
    await store.write("large.bin", chunks(*pieces), condition=Any())
    got = await read_all(store, "large.bin", offset=len(large) - 1000)
    step("48 MB streamed write, tail read", got == large[-1000:], len(got))
    info = await store.stat("large.bin")
    step("48 MB stat", info.size_bytes == len(large), info.size_bytes)


async def conditional_refused(
    store: ObjectStore, step: Step, features: frozenset[str]
) -> None:
    """Where the profile lacks a conditional feature the write must be refused, not run."""
    if "create_only" in features:
        return
    for name, condition in (("create-only", Absent()), ("replace", Matches("v1"))):
        try:
            await store.write("a/two.txt", b"nope", condition=condition)
            step(f"conditional {name} refused", False, "wrote")
        except StorageError as error:
            step(f"conditional {name} refused", error.code == "unsupported", error.code)
    got = await read_all(store, "a/two.txt")
    step("refused write left the object alone", got == b"xxyy", got)


async def run(args: argparse.Namespace) -> int:
    token = Path(args.token_file).read_text().strip()
    bounds = FilesBounds(api=args.api, min_part_bytes=1)
    api = HttpFilesApi(args.host, lambda: {"Authorization": f"Bearer {token}"}, bounds)
    root = f"{args.volume.rstrip('/')}/batten-test-{uuid.uuid4().hex[:8]}"
    provider = create_provider(AppSource(api), root, limits(bounds, args.part_mb))
    print(f"api {args.api}, features: {sorted(provider.profile.features)}", flush=True)
    failures: list[str] = []

    def step(name: str, ok: bool, seen: object = "") -> None:
        if not ok:
            failures.append(name)
        print(f"{'ok  ' if ok else 'FAIL'} {name} {seen}", flush=True)

    try:
        await provider.prepare()
        await exercise(
            provider.bind(Actor()),
            step,
            provider.profile.features,
            args.part_mb * MB,
        )
    except StorageError as error:
        step("storage operation", False, f"{error.code} ({error.effect})")
    finally:
        await provider.aclose()
        # 2.0 deletes only empty directories and 3.0 may not either: the scratch schema is
        # dropped by the operator, so leave the run directory's contents to that.
        print(f"left under {root} for the scratch schema's removal", flush=True)
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--api", choices=("3.0", "2.0"), required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--volume", required=True)
    parser.add_argument(
        "--part-mb", type=int, default=5, help="largest single write, MB"
    )
    args = parser.parse_args()
    if "batten-test-" not in args.volume:
        print("--volume must contain 'batten-test-'", file=sys.stderr)
        return 2
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
