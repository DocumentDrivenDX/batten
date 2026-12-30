"""Provider catalog for the microsite: pages, cards and the home section, from docs/services.json."""

import html
import json
import re
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
GUIDE = ROOT / "docs/helix/guide/developer"
REPO = "https://github.com/DocumentDrivenDX/batten"
INVENTORY: list[dict[str, Any]] = json.loads((ROOT / "docs/services.json").read_text())[
    "services"
]
CATEGORIES = [
    (
        "data",
        "Data and storage",
        [
            "relational-data",
            "object-storage",
            "graph-data",
            "ontology",
            "governed-data",
            "vector-search",
        ],
    ),
    (
        "automation",
        "Messaging, jobs and models",
        [
            "messaging",
            "realtime",
            "notifications",
            "scheduled-jobs",
            "background-runs",
            "ai-model",
        ],
    ),
    (
        "governance",
        "Identity, access and platform",
        [
            "identity",
            "identity-directory",
            "permission-requests",
            "secrets",
            "network-egress",
            "platform-assets",
            "service-binding",
        ],
    ),
]


def provider_slug(name: str) -> str:
    return "provider-" + name.removeprefix("batten.").replace(".", "-").replace(
        "_", "-"
    )


def provider_index() -> dict[str, list[dict[str, Any]]]:
    """Each provider module name, with the capabilities it serves, from the inventory."""
    found: dict[str, list[dict[str, Any]]] = {}
    for service in INVENTORY:
        if service["kind"] != "capability":
            continue
        for item in service.get("providers", []):
            found.setdefault(str(item["name"]), []).append(service)
    return found


PROVIDERS = provider_index()
PROVIDER_SLUGS = {provider_slug(name): name for name in PROVIDERS}


def counts() -> tuple[int, int]:
    """Shipped and designed capabilities, from the inventory."""
    found = [s for s in INVENTORY if s["kind"] == "capability"]
    return (
        sum(s["status"] == "shipped" for s in found),
        sum(s["status"] == "designed" for s in found),
    )


def badge(status: str) -> str:
    return f'<span class="badge {status}">{status}</span>'


CARD = re.compile(r"<!-- (provider|store|evidence): (.+?) -->")


def provider_card(name: str) -> dict[str, str]:
    """The one-line store and evidence a provider page states about itself."""
    slug = provider_slug(name)
    source = (GUIDE / f"{slug}.md").read_text()
    card = dict(CARD.findall(source))
    if (
        card.get("provider") != name
        or not card.get("store")
        or not card.get("evidence")
    ):
        raise ValueError(
            f"{slug}.md needs provider, store and evidence comments for {name}"
        )
    return card


def module_path(name: str) -> Path:
    """The source file that holds a provider module."""
    rel = name.replace(".", "/")
    for pattern in (f"packages/*/src/{rel}.py", f"packages/*/src/{rel}/__init__.py"):
        found = sorted(ROOT.glob(pattern))
        if found:
            return found[0]
    raise ValueError(f"No source file for provider {name}")


def package_name(path: Path) -> str:
    project = path.relative_to(ROOT / "packages").parts[0]
    meta = tomllib.loads((ROOT / "packages" / project / "pyproject.toml").read_text())
    return str(meta["project"]["name"])


def check_provider_pages() -> None:
    """Every inventory provider has a page, and every provider page names an inventory provider."""
    files = {p.stem for p in GUIDE.glob("provider-*.md")}
    missing = sorted(set(PROVIDER_SLUGS) - files)
    extra = sorted(files - set(PROVIDER_SLUGS))
    if missing or extra:
        raise ValueError(
            f"Provider pages out of step with docs/services.json: missing {missing}, unlisted {extra}"
        )
    covered = {c for _, _, ids in CATEGORIES for c in ids}
    shipped = {
        str(s["id"])
        for s in INVENTORY
        if s["kind"] == "capability" and s.get("providers")
    }
    if covered != shipped:
        raise ValueError(
            f"Provider categories out of step with the inventory: {sorted(covered ^ shipped)}"
        )


def glance(name: str, link: Callable[[dict[str, Any]], str]) -> str:
    """A fact table for one provider, from the inventory and the source tree."""
    caps = PROVIDERS[name]
    path = module_path(name)
    rows = [
        (
            "Provides",
            "<br>".join(
                f"<strong>{html.escape(str(c['id']))}</strong> "
                f"<code>{c['interface']['id']}/{c['interface']['version']}</code>"
                for c in caps
            ),
        ),
        (
            "Hosts",
            ", ".join(
                dict.fromkeys(
                    str(p["host"])
                    for c in caps
                    for p in c["providers"]
                    if p["name"] == name
                )
            ),
        ),
        ("Status", " ".join(dict.fromkeys(badge(str(c["status"])) for c in caps))),
        ("Import", f"<code>{html.escape(name)}</code>"),
        ("Package", f"<code>{package_name(path)}</code>"),
        (
            "Source",
            f'<a href="{REPO}/blob/main/{path.relative_to(ROOT)}"><code>{path.relative_to(ROOT)}</code></a>',
        ),
        (
            "Docs",
            "<br>".join(link(c) + f" ({html.escape(str(c['id']))})" for c in caps),
        ),
    ]
    body = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in rows)
    return f'<div class="table-wrap glance"><table><tbody>{body}</tbody></table></div>'


def provider_record(name: str) -> str:
    """The inventory's tests and known gaps for the capabilities a provider serves."""
    blocks = []
    for cap in PROVIDERS[name]:
        found = [str(g) for g in cap.get("gaps", [])]
        tests = "".join(
            f"<li><code>{html.escape(str(t))}</code></li>" for t in cap.get("tests", [])
        )
        items = "".join(f"<li>{html.escape(g)}</li>" for g in found)
        blocks.append(
            f"<details><summary>Inventory record for {html.escape(str(cap['id']))}: "
            f"{len(found)} known gaps</summary>"
            + (f"<p>Tests</p><ul>{tests}</ul>" if tests else "")
            + (
                f"<p>Known gaps, shared by every provider of the capability</p><ul>{items}</ul>"
                if items
                else ""
            )
            + "</details>"
        )
    return "".join(blocks)


def providers_body() -> tuple[str, list[tuple[str, str]]]:
    shipped, _ = counts()
    by_id = {str(s["id"]): s for s in INVENTORY if s["kind"] == "capability"}
    intro = (
        f"<p>Batten ships {len(PROVIDERS)} providers for {shipped} capabilities. A capability is "
        "what an application declares. A provider is the code that answers it on one host, "
        "backed by a file, a database or a platform service. The operator binds the provider; "
        "the application never names one.</p>"
        "<p>Each provider has a page with its configuration, a minimal example, how to test "
        "with its local stand-in, and its known limits. Read the evidence column before you "
        "rely on one: several providers have run on a workspace only in part, or not at all.</p>"
        "<p>This inventory lists capability providers only. The in-memory stand-ins for tests "
        "(<code>batten.jobs.memory</code>, <code>batten.notify.memory</code>, "
        "<code>batten.invitations.memory</code>) and the store components that have no capability "
        "of their own (<code>batten.postgres.jobs</code>, <code>batten.postgres.identity</code>, "
        "<code>batten.postgres.model</code>) have no entries.</p>"
    )
    toc: list[tuple[str, str]] = []
    sections = []
    head = "".join(
        f"<th>{h}</th>"
        for h in ("Provider", "Capability", "Host", "Backed by", "Evidence")
    )
    for key, title, ids in CATEGORIES:
        rows = []
        for cap_id in ids:
            cap = by_id[cap_id]
            for item in cap["providers"]:
                name = str(item["name"])
                card = provider_card(name)
                slug = provider_slug(name)
                rows.append(
                    f'<tr><td><a href="{slug}.html"><code>{html.escape(name)}</code></a></td>'
                    f"<td>{html.escape(cap_id)}<br><small><code>{cap['interface']['id']}/{cap['interface']['version']}</code></small></td>"
                    f"<td>{html.escape(str(item['host']))}</td>"
                    f"<td>{html.escape(card['store'])}</td>"
                    f"<td>{html.escape(card['evidence'])}</td></tr>"
                )
        toc.append((key, title))
        sections.append(
            f'<h2 id="{key}">{title}</h2><div class="table-wrap catalog providers-table">'
            f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        )
    unserved = (
        '<h2 id="built-not-served">Built and not served by a host</h2>'
        "<p>Two capabilities are designed, and no provider is bound for either.</p><ul>"
        "<li>Headless browser: the <code>batten.chromium</code> provider is built and passed its conformance cases "
        "against a real browser on macOS. The local and Databricks hosts can build it, no host has served a render, and SD-037 bars headless Chromium from hosts. "
        '<a href="headless-browser.html">Read the guide.</a></li>'
        "<li>Pinned executables: the client and a local runner are built. No host builds a binding, and the local and "
        'Databricks hosts refuse an application that declares a tool. <a href="pinned-executables.html">Read the guide.</a></li></ul>'
    )
    toc.append(("built-not-served", "Built and not served by a host"))
    how = (
        '<h2 id="request-a-provider">Add or request a provider</h2>'
        "<p>The provider list is generated from "
        f'<a href="{REPO}/blob/main/docs/services.json">docs/services.json</a>, so every entry has a page and every page has an entry. '
        'The <a href="services.html">Services page</a> lists capabilities and modules, and '
        '<a href="hosting.html">Choose a host</a> explains how an operator binds a provider.</p>'
    )
    toc.append(("request-a-provider", "Add or request a provider"))
    return intro + "".join(sections) + unserved + how, toc


def providers_home() -> str:
    by_id = {str(s["id"]): s for s in INVENTORY if s["kind"] == "capability"}
    groups = []
    for _, title, ids in CATEGORIES:
        names = list(
            dict.fromkeys(str(p["name"]) for i in ids for p in by_id[i]["providers"])
        )
        items = "".join(
            f'<li><a href="{provider_slug(n)}.html">{html.escape(n.removeprefix("batten."))}</a></li>'
            for n in names
        )
        groups.append(
            f'<div class="provider-group"><h3>{title} <small>{len(names)} providers</small></h3><ul>{items}</ul></div>'
        )
    shipped, designed = counts()
    return f"""<section class="section-wrap providers-home" id="providers" aria-labelledby="providers-title"><p class="eyebrow">PROVIDERS</p><h2 id="providers-title">{len(PROVIDERS)} providers behind {shipped} capabilities.</h2><p>An application declares a capability. The operator binds a provider for it: a SQLite file on a laptop, PostgreSQL 18, Lakebase or a Databricks service. Each provider has its own page with configuration, a minimal example, a local stand-in for tests and its known limits.</p>
<div class="hero-actions"><a class="button primary" href="providers.html">Compare all providers <span>↗</span></a><a class="button secondary" href="services.html">Capabilities and gaps <span>↗</span></a></div>
<div class="provider-groups">{"".join(groups)}</div></section>"""
