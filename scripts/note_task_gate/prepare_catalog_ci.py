"""Fetch a hash-pinned catalog wheelhouse from Batten's release storage."""

import argparse
import re
import shutil
import urllib.request
from pathlib import Path
from zipfile import ZipFile

from catalog import WHEELS, wheel_pins
from gate import require, sha

MAX_BYTES = 8 * 1024 * 1024
DOWNLOAD = "https://github.com/DocumentDrivenDX/batten/releases/download"
ASSET = "note-task-catalog-wheels.zip"


def download(url: str, target: Path, digest: str, *, maximum: int = MAX_BYTES) -> None:
    require(
        re.fullmatch(r"[0-9a-f]{64}", digest), "catalog release asset digest required"
    )
    with urllib.request.urlopen(url, timeout=45) as source, target.open("xb") as output:
        size = 0
        while block := source.read(1024 * 1024):
            size += len(block)
            require(size <= maximum, "catalog release asset exceeds its size limit")
            output.write(block)
    require(sha(target) == digest, "catalog release asset pin differs")


def extract(archive: Path, wheelhouse: Path) -> None:
    expected = WHEELS | {"SHA256SUMS.json"}
    with ZipFile(archive) as package:
        entries = package.infolist()
        require(
            len(entries) == len(expected)
            and {item.filename for item in entries} == expected
            and sum(item.file_size for item in entries) <= MAX_BYTES,
            "catalog wheel archive inventory differs",
        )
        wheelhouse.mkdir()
        for item in entries:
            with (
                package.open(item) as source,
                (wheelhouse / item.filename).open("xb") as target,
            ):
                shutil.copyfileobj(source, target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--release", required=True)
    parser.add_argument("--asset-sha256", required=True)
    parser.add_argument("--lock-sha256", required=True)
    args = parser.parse_args()
    require(
        re.fullmatch(r"note-task-catalog-[a-z0-9.-]{1,48}", args.release),
        "catalog release tag differs",
    )
    archive = args.directory / ASSET
    wheelhouse = args.directory / "catalog-wheels"
    try:
        download(f"{DOWNLOAD}/{args.release}/{ASSET}", archive, args.asset_sha256)
        extract(archive, wheelhouse)
        pins = wheel_pins(wheelhouse, args.lock_sha256)
        print(f"Verified {len(pins)} catalog wheels.")
    finally:
        archive.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
