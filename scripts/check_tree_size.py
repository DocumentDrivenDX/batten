"""Keep large generated files out of git with per-file and data-file limits."""

from __future__ import annotations

import subprocess
from pathlib import Path

MAX_FILE_BYTES = 250_000
MAX_DATA_BYTES = 1_500_000
CODE_AND_TEXT_SUFFIXES = {
    ".py",
    ".ts",
    ".js",
    ".md",
    ".sh",
    ".sql",
    ".toml",
    ".yml",
    ".yaml",
    ".html",
    ".css",
    ".graphql",
}


def is_data_file(path: str) -> bool:
    name = Path(path).name
    return (
        not name.startswith("LICENSE")
        and Path(path).suffix.lower() not in CODE_AND_TEXT_SUFFIXES
    )


def problems(sizes: dict[str, int]) -> list[str]:
    found = [
        f"{path}: {size} bytes exceeds the {MAX_FILE_BYTES} byte file limit"
        for path, size in sorted(sizes.items())
        if size > MAX_FILE_BYTES
    ]
    data_files = {path: size for path, size in sizes.items() if is_data_file(path)}
    total = sum(data_files.values())
    if total > MAX_DATA_BYTES:
        largest = sorted(data_files.items(), key=lambda item: (-item[1], item[0]))[:5]
        listing = ", ".join(f"{path} ({size} bytes)" for path, size in largest)
        found.append(
            f"tracked data files total {total} bytes; limit is {MAX_DATA_BYTES}; "
            f"five largest: {listing}"
        )
    return found


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    names = subprocess.run(
        ["git", "ls-files"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.splitlines()
    sizes = {
        name: (root / name).stat().st_size for name in names if (root / name).is_file()
    }
    found = problems(sizes)
    if found:
        raise SystemExit("\n".join(found))
    data = {path: size for path, size in sizes.items() if is_data_file(path)}
    print(
        f"{len(data)} tracked data files, {sum(data.values())} bytes: "
        f"within {MAX_DATA_BYTES} bytes; single-file limit {MAX_FILE_BYTES} bytes."
    )


if __name__ == "__main__":
    main()
