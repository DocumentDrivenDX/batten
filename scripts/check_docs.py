"""Keep the documentation from rotting: links resolve, contract IDs are unique, the
generated tables are current and every guide reaches the microsite."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
FENCE = re.compile(r"```.*?```", re.S)
SKIP = ("evidence",)


def tracked(root: Path, pattern: str) -> list[Path]:
    names = subprocess.run(
        ["git", "ls-files", pattern],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    return [Path(name) for name in names]


def broken_links(root: Path, files: list[Path], generated: set[str]) -> list[str]:
    found: list[str] = []
    for path in files:
        if any(part in SKIP for part in path.parts):
            continue
        text = FENCE.sub("", (root / path).read_text())
        for target in LINK.findall(text):
            local = target.split("#")[0]
            if re.match(r"(https?:|mailto:)", target) or not local:
                continue
            if local.endswith(".html") and local[:-5] in generated:
                continue
            if not ((root / path).parent / local).exists():
                found.append(f"{path}: broken link {target}")
    return found


def contract_ids(root: Path) -> list[str]:
    found: list[str] = []
    seen: dict[str, str] = {}
    for path in sorted((root / "docs/helix/02-design/contracts").glob("CONTRACT-*.md")):
        match = re.search(r"^  id: (CONTRACT-\d+)$", path.read_text(), re.M)
        if match is None:
            found.append(f"{path.name}: no ddx id")
            continue
        ident = match.group(1)
        if not path.name.startswith(ident + "-"):
            found.append(f"{path.name}: file name does not start with its id {ident}")
        if ident in seen:
            found.append(f"{ident} is used by {seen[ident]} and {path.name}")
        seen[ident] = path.name
    return found


def site_pages(root: Path) -> tuple[set[str], set[str]]:
    """The slugs the site builder publishes, and the ones it generates rather than reads."""
    out = subprocess.run(
        [sys.executable, "docs/helix/site/build.py", "--pages"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    listed = json.loads(out)
    return set(listed["pages"]), set(listed["generated"])


def unpublished(root: Path) -> list[str]:
    pages, generated = site_pages(root)
    guides = {p.stem for p in (root / "docs/helix/guide/developer").glob("*.md")}
    found = [
        f"guide {slug}.md is not on the microsite" for slug in sorted(guides - pages)
    ]
    found += [
        f"site page {slug} has no guide" for slug in sorted(pages - guides - generated)
    ]
    services = json.loads((root / "docs/services.json").read_text())["services"]
    for service in services:
        guide = str(service.get("guide") or "")
        if guide.startswith("docs/helix/guide/developer/"):
            slug = Path(guide).stem
            if slug not in pages:
                found.append(f"{service['id']}: guide {slug} is not on the microsite")
    return found


def stale_tables(root: Path) -> list[str]:
    result = subprocess.run(
        [sys.executable, "scripts/services_docs.py", "--check"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    return [] if result.returncode == 0 else [result.stderr.strip() or "SERVICES.md"]


def stale_api_reference(root: Path) -> list[str]:
    result = subprocess.run(
        [sys.executable, "scripts/api_reference.py", "--check"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    return [] if result.returncode == 0 else [result.stderr.strip() or "api-reference"]


def problems(root: Path) -> list[str]:
    files = tracked(root, "*.md")
    return (
        broken_links(root, files, site_pages(root)[1])
        + contract_ids(root)
        + unpublished(root)
        + stale_tables(root)
        + stale_api_reference(root)
    )


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    found = problems(root)
    if found:
        raise SystemExit("documentation problems:\n  " + "\n  ".join(found))
    print("Documentation links, contract IDs, tables and site pages are consistent.")


if __name__ == "__main__":
    main()
