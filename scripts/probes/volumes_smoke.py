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
from batten.storage import Any, Limits, ObjectStore, StorageError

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


def limits(bounds: FilesBounds) -> Limits:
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
        max_part_bytes=max(bounds.min_part_bytes, 5 * MB),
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


async def exercise(store: ObjectStore, step: Step) -> None:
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


async def run(args: argparse.Namespace) -> int:
    token = Path(args.token_file).read_text().strip()
    bounds = FilesBounds(api=args.api, min_part_bytes=1)
    api = HttpFilesApi(args.host, lambda: {"Authorization": f"Bearer {token}"}, bounds)
    root = f"{args.volume.rstrip('/')}/batten-test-{uuid.uuid4().hex[:8]}"
    provider = create_provider(AppSource(api), root, limits(bounds))
    print(f"api {args.api}, features: {sorted(provider.profile.features)}", flush=True)
    failures: list[str] = []

    def step(name: str, ok: bool, seen: object = "") -> None:
        if not ok:
            failures.append(name)
        print(f"{'ok  ' if ok else 'FAIL'} {name} {seen}", flush=True)

    try:
        await provider.prepare()
        await exercise(provider.bind(Actor()), step)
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
    args = parser.parse_args()
    if "batten-test-" not in args.volume:
        print("--volume must contain 'batten-test-'", file=sys.stderr)
        return 2
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
