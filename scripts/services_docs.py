"""Render the tables in docs/SERVICES.md from docs/services.json, so they cannot drift.

`python scripts/services_docs.py` rewrites them; `--check` fails when they are stale."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

Service = dict[str, Any]
BLOCKS = ("capabilities", "modules", "documented")


def _contract(service: Service) -> str:
    match = re.search(r"CONTRACT-\d+", str(service.get("contract") or ""))
    return match.group(0) if match else "none"


def _code(names: list[str]) -> str:
    return ", ".join(f"`{name}`" for name in names) or "none"


def _providers(service: Service) -> str:
    found = [f"`{p['name']}` ({p['host']})" for p in service.get("providers") or []]
    return ", ".join(found) or "none"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def capabilities(services: list[Service]) -> str:
    rows = [
        "| Capability | Interface | Status | Providers today | Contract |",
        "|---|---|---|---|---|",
    ]
    for s in services:
        if s["kind"] != "capability":
            continue
        face = s.get("interface")
        ident = f"`{face['id']}/{face['version']}`" if face else "none declared"
        rows.append(
            f"| {s['id']} | {ident} | {s['status']} | {_providers(s)} | {_contract(s)} |"
        )
    return "\n".join(rows)


def modules(services: list[Service]) -> str:
    rows = [
        "| Module | Import | Status | Package | What it does | Known gaps |",
        "|---|---|---|---|---|---|",
    ]
    for s in services:
        if s["kind"] != "module":
            continue
        gaps = "; ".join(s["gaps"]) or "none listed"
        rows.append(
            f"| {s['id']} | {_code(s['imports'])} | {s['status']} | "
            f"{s['package'] or 'none'} | {_cell(s['summary'])} | {_cell(gaps)} |"
        )
    return "\n".join(rows)


def documented(services: list[Service]) -> str:
    rows = ["| Service | Status | Guide | Contract |", "|---|---|---|---|"]
    for s in services:
        guide = s.get("guide")
        link = f"`{guide}`" if guide else "none"
        rows.append(f"| {s['id']} | {s['status']} | {link} | {_contract(s)} |")
    return "\n".join(rows)


def render(services: list[Service]) -> dict[str, str]:
    return {
        "capabilities": capabilities(services),
        "modules": modules(services),
        "documented": documented(services),
    }


def apply(text: str, blocks: dict[str, str]) -> str:
    for name in BLOCKS:
        pattern = re.compile(
            rf"(<!-- services:{name} -->)\n.*?(<!-- /services:{name} -->)", re.S
        )
        if not pattern.search(text):
            raise SystemExit(f"docs/SERVICES.md has no services:{name} markers")
        text = pattern.sub(
            lambda m: m.group(1) + "\n" + blocks[name] + "\n" + m.group(2), text
        )
    return text


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    services = json.loads((root / "docs/services.json").read_text())["services"]
    page = root / "docs/SERVICES.md"
    current = page.read_text()
    fresh = apply(current, render(services))
    if "--check" in sys.argv:
        if fresh != current:
            raise SystemExit(
                "docs/SERVICES.md is stale; run: uv run python scripts/services_docs.py"
            )
        print("docs/SERVICES.md matches docs/services.json.")
        return
    page.write_text(fresh)
    print("Rewrote the tables in docs/SERVICES.md.")


if __name__ == "__main__":
    main()
