"""Fetch and verify the exact macOS arm64 uv executable pinned by the gate."""

import argparse
import hashlib
import io
import urllib.request
from pathlib import Path
from zipfile import ZipFile

from gate import HERE, read, require

WHEEL = (
    "https://files.pythonhosted.org/packages/26/44/"
    "5a8733dd1b2e8d6f9cffd1ff6428a3e11dcc7e146a7657e32cfb8d9fb4a4/"
    "uv-0.13.4-py3-none-macosx_11_0_arm64.whl"
)
WHEEL_BYTES = 14_433_723
WHEEL_SHA256 = "95f4eb2b991b53b50ec2b18ab612fca8ba1e7a75a47af0331fb8bcd21da3eb03"
MEMBER = "uv-0.13.4.data/scripts/uv"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    args = parser.parse_args()
    with urllib.request.urlopen(WHEEL, timeout=45) as response:
        wheel = response.read(WHEEL_BYTES + 1)
    require(
        len(wheel) == WHEEL_BYTES and hashlib.sha256(wheel).hexdigest() == WHEEL_SHA256,
        "macOS uv wheel pin differs",
    )
    with ZipFile(io.BytesIO(wheel)) as archive:
        binary = archive.read(MEMBER)
    expected = read(HERE / "toolchain-20261111.json")["macos"]["uv"]
    require(
        hashlib.sha256(binary).hexdigest() == expected,
        "macOS uv executable pin differs",
    )
    with args.executable.open("xb") as output:
        output.write(binary)
    args.executable.chmod(0o700)


if __name__ == "__main__":
    main()
