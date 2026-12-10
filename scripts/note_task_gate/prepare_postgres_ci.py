"""Fetch an exact PostgreSQL reader wheelhouse for a local qualification host."""

import argparse
import re
import shutil
from pathlib import Path
from zipfile import ZipFile

from gate import require
from postgres_catalog import ADMIN_WHEEL, LOCK, LOCKS, MANIFEST, WHEEL_NAME, reader_pins
from prepare_catalog_ci import DOWNLOAD, download

MAX_BYTES = 128 * 1024 * 1024


def extract(archive: Path, directory: Path) -> None:
    with ZipFile(archive) as package:
        entries = package.infolist()
        names = {item.filename for item in entries}
        require(
            len(entries) == len(names)
            and {LOCK, MANIFEST} < names
            and all(WHEEL_NAME.fullmatch(name) for name in names - LOCKS - {MANIFEST})
            and sum(item.file_size for item in entries) <= MAX_BYTES,
            "invalid PostgreSQL reader archive inventory",
        )
        directory.mkdir()
        for item in entries:
            with (
                package.open(item) as source,
                (directory / item.filename).open("xb") as output,
            ):
                shutil.copyfileobj(source, output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--target", choices=("macos", "linux", "apps"), required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--asset-sha256", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args()
    require(
        re.fullmatch(r"note-task-(?:postgres|catalog)-[a-z0-9.-]{1,47}", args.release),
        "PostgreSQL reader release tag differs",
    )
    name = f"note-task-postgres-{args.target}.zip"
    archive = args.directory / name
    wheelhouse = args.directory / f"postgres-{args.target}-wheels"
    try:
        download(
            f"{DOWNLOAD}/{args.release}/{name}",
            archive,
            args.asset_sha256,
            maximum=MAX_BYTES,
        )
        extract(archive, wheelhouse)
        pins = reader_pins(wheelhouse, args.manifest_sha256)
        reader_count = sum(
            name.endswith(".whl") and not name.startswith(ADMIN_WHEEL) for name in pins
        )
        print(f"Verified {reader_count} PostgreSQL reader wheels for {args.target}.")
        if len(pins.keys() & LOCKS) == 2:
            print(
                f"Verified the PostgreSQL admin lock and migration runtime for {args.target}."
            )
    finally:
        archive.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
