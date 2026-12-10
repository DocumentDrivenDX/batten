"""Boot the staged Apps fixture from separate offline reader and administrator installs."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def install(cohort: str, directory: Path) -> Path:
    subprocess.run(
        [
            "uv",
            "venv",
            "--offline",
            "--no-python-downloads",
            "--python",
            "3.11",
            str(directory),
        ],
        check=True,
    )
    python = directory / "bin/python"
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--offline",
            "--no-index",
            "--require-hashes",
            "--only-binary",
            ":all:",
            "--python",
            str(python),
            "--find-links",
            str(ROOT / "reader_wheels"),
            "-r",
            str(ROOT / f"{cohort}.lock"),
        ],
        check=True,
    )
    subprocess.run(["uv", "pip", "check", "--python", str(python)], check=True)
    return python


def serve(data: Path, reader: str) -> None:
    import pgserver

    with pgserver.get_server(data / "postgres-data", cleanup_mode="delete") as server:
        dsn = server.get_uri("postgres")
        subprocess.run(
            [
                sys.executable,
                "-I",
                str(ROOT / "catalog_admin.py"),
                "install",
                "--dsn",
                dsn,
                "--data",
                str(data),
            ],
            check=True,
        )
        subprocess.run(
            [reader, "-I", str(ROOT / "reader_server.py"), str(data)],
            env={**os.environ, "FIXTURE_DATABASE_URI": dsn},
            check=True,
        )


def main() -> None:
    environment = {**os.environ, "PYTHONNOUSERSITE": "1"}
    for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONOPTIMIZE"):
        environment.pop(name, None)
    with tempfile.TemporaryDirectory(prefix="batten-note-task-apps-") as temporary:
        data = Path(temporary)
        xdg_runtime = data / "xdg-runtime"
        xdg_runtime.mkdir(mode=0o700)
        admin = install("admin", data / "admin-env")
        reader = install("reader", data / "reader-env")
        subprocess.run(
            [str(admin), "-I", __file__, "--serve", temporary, str(reader)],
            env={
                **environment,
                "XDG_RUNTIME_DIR": str(xdg_runtime),
                "FIXTURE_ADMIN_PYTHON": str(admin),
                "FIXTURE_DATA_DIR": temporary,
            },
            check=True,
        )


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--serve":
        serve(Path(sys.argv[2]), sys.argv[3])
    else:
        main()
