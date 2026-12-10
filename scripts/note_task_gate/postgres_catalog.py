"""Stage a pinned PostgreSQL catalog reader while retaining the prepared admin cohort."""

import re
import shutil
from pathlib import Path
from typing import TypedDict

from gate import HERE, read, require, sha

MANIFEST = "SHA256SUMS.json"
LOCK = "reader.lock"
ADMIN_LOCK = "admin.lock"
LOCKS = {LOCK, ADMIN_LOCK}
ADMIN_WHEEL = "umf_migration_runtime-"
HEX_DIGEST = re.compile(r"[a-f0-9]{64}")
WHEEL_NAME = re.compile(r"[A-Za-z0-9_.+-]+\.whl")


class ReaderReceipt(TypedDict):
    readerManifestSha256: str
    files: dict[str, str]


def reader_pins(wheelhouse: Path, expected: str) -> dict[str, str]:
    manifest = wheelhouse / MANIFEST
    require(
        HEX_DIGEST.fullmatch(expected)
        and not manifest.is_symlink()
        and sha(manifest) == expected,
        "PostgreSQL reader manifest pin differs",
    )
    pins = read(manifest)
    require(
        type(pins) is dict
        and LOCK in pins
        and len(pins) > 1
        and all(name in LOCKS or WHEEL_NAME.fullmatch(name) for name in pins)
        and {path.name for path in wheelhouse.iterdir()} == pins.keys() | {MANIFEST},
        "PostgreSQL reader wheelhouse inventory differs",
    )
    admin_wheels = {name for name in pins if name.startswith(ADMIN_WHEEL)}
    require(
        len(admin_wheels) == int(ADMIN_LOCK in pins),
        "PostgreSQL admin lock and wheel must be pinned together",
    )
    for name, digest in pins.items():
        path = wheelhouse / name
        require(
            type(digest) is str
            and path.is_file()
            and not path.is_symlink()
            and sha(path) == digest,
            f"PostgreSQL reader pin differs: {name}",
        )
    return pins


def stage_reader(wheelhouse: Path, expected: str, work: Path) -> ReaderReceipt:
    pins = reader_pins(wheelhouse, expected)
    wheels = work / "catalog-reader-wheels"
    wheels.mkdir()
    for name, digest in pins.items():
        target = work / f"catalog-{name}" if name in LOCKS else wheels / name
        shutil.copyfile(wheelhouse / name, target)
        require(sha(target) == digest, f"staged PostgreSQL reader pin differs: {name}")
    has_admin = ADMIN_LOCK in pins
    (work / "catalog-reader-count").write_text(str(len(pins) - (3 if has_admin else 1)))
    if has_admin:
        shutil.copyfile(HERE / "catalog_admin.py", work / "catalog_admin.py")
    shutil.copyfile(
        HERE / "verify_catalog_reader.py", work / "verify_catalog_reader.py"
    )
    return {"readerManifestSha256": expected, "files": pins}
