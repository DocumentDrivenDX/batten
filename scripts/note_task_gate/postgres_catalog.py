"""Stage a pinned PostgreSQL catalog reader while retaining the prepared admin cohort."""

import re
import shutil
from pathlib import Path

from gate import HERE, read, require, sha

MANIFEST = "SHA256SUMS.json"
LOCK = "reader.lock"
HEX_DIGEST = re.compile(r"[a-f0-9]{64}")
WHEEL_NAME = re.compile(r"[A-Za-z0-9_.+-]+\.whl")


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
        and all(name == LOCK or WHEEL_NAME.fullmatch(name) for name in pins)
        and {path.name for path in wheelhouse.iterdir()} == pins.keys() | {MANIFEST},
        "PostgreSQL reader wheelhouse inventory differs",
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


def stage_reader(wheelhouse: Path, expected: str, work: Path) -> dict[str, object]:
    pins = reader_pins(wheelhouse, expected)
    wheels = work / "catalog-reader-wheels"
    wheels.mkdir()
    for name, digest in pins.items():
        target = work / "catalog-reader.lock" if name == LOCK else wheels / name
        shutil.copyfile(wheelhouse / name, target)
        require(sha(target) == digest, f"staged PostgreSQL reader pin differs: {name}")
    (work / "catalog-reader-count").write_text(str(len(pins) - 1))
    shutil.copyfile(
        HERE / "verify_catalog_reader.py", work / "verify_catalog_reader.py"
    )
    return {"readerManifestSha256": expected, "files": pins}
