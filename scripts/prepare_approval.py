"""Build the approval desk web assets and wheels and install them into .cache/approval-runtime."""

from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
from pathlib import Path

PACKAGES = ("batten-storage", "batten", "batten-local")
FIND_LINKS = "https://github.com/DocumentDrivenDX/pgserver/releases/expanded_assets/pg18.6-pgv0.8.6-r2"
# The same commits the CI check job checks out. Do not move them here alone.
LINTEL_COMMIT = "b4af3474e2f8c89bc4892d6587366a3fb013fefe"
UMF_COMMIT = "63a45f6d9fe5847a0f9fe575ce28a87b1619e71a"


def run(args: list[str], cwd: Path) -> None:
    subprocess.run(args, cwd=cwd, check=True)


def assets(root: Path) -> None:
    """Bundle the TypeScript pages into .cache/approval-ui, which the app wheel includes."""
    target = root / ".cache/approval-ui"
    target.mkdir(parents=True, exist_ok=True)
    source = root / "examples/approval-desk/web"
    run(
        [
            "bun",
            "build",
            str(source / "app.ts"),
            str(source / "requests.ts"),
            str(source / "assistant.ts"),
            "--target=browser",
            "--format=esm",
            "--outdir",
            str(target),
        ],
        root,
    )
    for name in (
        "index.html",
        "requests.html",
        "assistant.html",
        "style.css",
        "tokens.css",
        "thumbnail.svg",
    ):
        (target / name).write_bytes((source / name).read_bytes())


def build(root: Path, project: Path, wheels: Path) -> Path:
    metadata = tomllib.loads((project / "pyproject.toml").read_text())["project"]
    run(
        [
            "uv",
            "build",
            "--wheel",
            "--out-dir",
            str(wheels),
            str(project),
        ],
        root,
    )
    name = metadata["name"].replace("-", "_")
    return wheels / f"{name}-{metadata['version']}-py3-none-any.whl"


def constraints(root: Path, path: Path) -> None:
    lock = tomllib.loads((root / "uv.lock").read_text())
    path.write_text(
        "\n".join(
            p["name"] + "==" + p["version"]
            for p in lock["package"]
            if "registry" in p.get("source", {})
        )
        + "\n"
    )


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--app-only", action="store_true", help="rebuild only the example app"
    )
    parser.add_argument(
        "--assets-only", action="store_true", help="only bundle the web assets"
    )
    parser.add_argument(
        "--lintel",
        action="store_true",
        help="also install the lintel extra from the pinned local wheels",
    )
    return parser.parse_args(argv)


def at_commit(dest: Path, commit: str) -> bool:
    """True when dest is that commit and the worktree has no local source changes."""
    if not (dest / ".git").is_dir():
        return False
    found = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=dest,
        check=False,
        capture_output=True,
        text=True,
    )
    if found.returncode != 0 or found.stdout.strip() != commit:
        return False
    # Ignored build output is not source. A dirty tree must not be built.
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=dest,
        check=False,
        capture_output=True,
        text=True,
    )
    if status.returncode != 0 or status.stdout.strip():
        raise SystemExit(
            f"{dest} is at the pinned commit with local changes; "
            "delete that directory and run again"
        )
    return True


def checkout(url: str, commit: str, dest: Path) -> None:
    if at_commit(dest, commit):
        return
    if not (dest / ".git").is_dir():
        if dest.exists():
            raise SystemExit(f"{dest} exists and is not the pinned checkout")
        dest.mkdir(parents=True)
        run(["git", "init"], dest)
        run(["git", "remote", "add", "origin", url], dest)
    run(["git", "fetch", "--depth", "1", "origin", commit], dest)
    run(["git", "checkout", "--detach", "FETCH_HEAD"], dest)


def qualified(root: Path, wheels: Path) -> tuple[Path, Path]:
    """Build both pinned wheels. A published name must not satisfy this install."""
    lintel = root / ".cache/quality-lintel"
    checkout("https://github.com/DocumentDrivenDX/lintel", LINTEL_COMMIT, lintel)
    umf = root / ".cache/quality-umf"
    checkout("https://github.com/DocumentDrivenDX/umf", UMF_COMMIT, umf)
    executor = umf / "python/umf_access_generated_executor"
    return build(root, lintel, wheels), build(root, executor, wheels)


def install(
    root: Path,
    runtime: Path,
    wheels: Path,
    pins: Path,
    built: list[str],
    pinned: tuple[Path, ...] = (),
    extra: tuple[str, ...] = (),
) -> None:
    if not (runtime / "bin/python").exists():
        run(["uv", "venv", "--python", sys.executable, str(runtime)], root)
    requirements = [*built, *[str(path) for path in pinned]]
    reinstall = [
        arg
        for item in requirements
        for arg in ("--reinstall-package", Path(item).name.split("-")[0])
    ]
    run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(runtime / "bin/python"),
            "--prerelease=allow",
            "--constraint",
            str(pins),
            "--find-links",
            str(wheels),
            "--find-links",
            FIND_LINKS,
            *reinstall,
            *requirements,
            *extra,
        ],
        root,
    )
    print("Installed test wheels into", runtime)


def main() -> None:
    args = arguments()
    if args.lintel and (args.app_only or args.assets_only):
        raise SystemExit("--lintel installs the host and is not a partial rebuild")
    root = Path(__file__).resolve().parents[1]
    cache = root / ".cache"
    wheels = cache / "approval-wheels"
    wheels.mkdir(parents=True, exist_ok=True)
    assets(root)
    if args.assets_only:
        return
    pins = cache / "approval-constraints.txt"
    constraints(root, pins)
    app = str(build(root, root / "examples/approval-desk", wheels))
    if args.app_only:
        install(root, cache / "approval-runtime", wheels, pins, [app])
        return
    host = [str(build(root, root / "packages" / name, wheels)) for name in PACKAGES]
    pinned: tuple[Path, ...] = ()
    extra: tuple[str, ...] = ()
    if args.lintel:
        lintel_wheel, executor_wheel = qualified(root, wheels)
        adapter = build(root, root / "packages/batten-lintel", wheels)
        pinned = (lintel_wheel, executor_wheel, adapter)
        extra = ("novirhyza-batten-local[lintel]==0.1.0a3",)
    install(root, cache / "approval-runtime", wheels, pins, [*host, app], pinned, extra)
    install(root, cache / "prepared-runtime", wheels, pins, host)


if __name__ == "__main__":
    main()
