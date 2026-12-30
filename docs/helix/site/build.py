#!/usr/bin/env python3
"""Build the Batten design microsite from source-stamped guide pages. Stdlib only."""

import html
import json
import re
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any

import mdlite
from providers import (
    GUIDE,
    INVENTORY,
    PROVIDER_SLUGS,
    PROVIDERS,
    REPO,
    ROOT,
    badge,
    check_provider_pages,
    counts,
    glance,
    provider_record,
    provider_slug,
    providers_body,
    providers_home,
)

SITE = Path(__file__).resolve().parent
OUT = SITE / "dist"
VERSION = tomllib.loads((ROOT / "packages/batten/pyproject.toml").read_text())[
    "project"
]["version"]
PUBLIC_URL = "https://documentdrivendx.github.io/batten/"
DESCRIPTION = "Batten: declarative AI applications with explicit platform choices. Try the local approval desk preview, or explore the architecture for governed fleets."
PAGES = [
    ("index", "Overview"),
    ("example-approval-desk", "Get started"),
    ("providers", "Providers"),
    ("services", "Services"),
    ("composition", "Compose"),
    ("hosting", "Hosting"),
    ("architecture", "Architecture"),
    ("integrations", "Platform libraries"),
    ("deployment-schemas", "Schemas"),
    ("about", "About this guide"),
]
NAV = [
    ("index", "Overview"),
    ("example-approval-desk", "Get started"),
    ("providers", "Providers"),
    ("services", "Services"),
    ("composition", "Compose"),
    ("hosting", "Hosting"),
    ("architecture", "Architecture"),
    ("api-reference", "Reference"),
]
SERVICE_PAGES = [
    ("secrets-and-egress", "Secrets and egress"),
    ("jobs", "Jobs and schedules"),
    ("jobs-databricks", "Jobs on Databricks"),
    ("notifications", "Notifications"),
    ("graph-data", "Graph data"),
    ("realtime", "Realtime"),
    ("governed-data", "Governed data"),
    ("ai-model", "AI model"),
    ("vector-search", "Vector search"),
    ("messaging", "Messaging"),
    ("platform-assets", "Platform assets"),
    ("service-binding", "Service binding"),
    ("permission-requests", "Permission requests"),
    ("entitlements", "Resource entitlements"),
    ("identity-directory", "Identity directory"),
    ("ontology", "Ontology"),
    ("headless-browser", "Headless browser"),
    ("pinned-executables", "Pinned executables"),
    ("postgres-services", "PostgreSQL services"),
    ("api-reference", "API reference"),
]
HOST_PAGES = [
    ("hosting-local", "Host a bundle locally"),
    ("hosting-databricks", "Host on Databricks"),
    ("hosting-identity", "Identity on Databricks"),
    ("hosting-audit", "Audit record"),
    ("hosting-lakebase", "Relational data on Lakebase"),
    ("hosting-lakebase-shared-role", "Shared person role"),
    ("hosting-lakebase-operate", "Operate UMF tables"),
    ("hosting-lakebase-own", "Application operations on Lakebase"),
]
PAGES.extend(HOST_PAGES)
PAGES.extend(SERVICE_PAGES)
PAGES.extend(sorted(PROVIDER_SLUGS.items()))
GENERATED = {"services", "providers"}
MARK = '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 6h22M5 16h22M5 26h22M10 3v26M22 3v26"/></svg>'


def resolve(url: str) -> str:
    """Turn a guide link into a site page, a repository URL, or an anchor; refuse the rest."""
    if url.startswith(("https://", "#")):
        return url
    target, _, anchor = url.partition("#")
    if target.removesuffix(".html") in GENERATED and target.endswith(".html"):
        return url
    local = (GUIDE / target).resolve()
    if target.endswith(".md") and local.parent == GUIDE and local.is_file():
        slug = local.stem
        if slug not in dict(PAGES):
            raise ValueError(f"Guide link to a page that is not published: {url}")
        return f"{slug}.html" + (f"#{anchor}" if anchor else "")
    if not local.exists() or not local.is_relative_to(ROOT):
        raise ValueError(f"Unsupported or broken guide link: {url}")
    kind = "tree" if local.is_dir() else "blob"
    return f"{REPO}/{kind}/main/{local.relative_to(ROOT)}" + (
        f"#{anchor}" if anchor else ""
    )


mdlite.resolver = resolve
markdown = mdlite.markdown


def sources(text: str) -> str:
    refs = re.findall(r"<!-- helix:source ([^ ]+) sha256:[a-f0-9]+ -->", text)
    refs += [
        "docs/helix/02-design/contracts/" + name
        for name in dict.fromkeys(re.findall(r"(CONTRACT-\d+-[a-z0-9-]+\.md)\)", text))
    ]
    rows: list[str] = []
    for path in dict.fromkeys(refs):
        if not (ROOT / path).is_file():
            raise ValueError(f"Guide cites a missing source: {path}")
        label = path if path.endswith(".py") else Path(path).stem.replace("-", " ")
        rows.append(
            f'<li><a href="{REPO}/blob/main/{path}">{html.escape(label)}</a></li>'
        )
    if not rows:
        return ""
    return (
        '<details class="sources"><summary>Read the design sources <span>↗</span></summary><ul>'
        + "".join(rows)
        + "</ul></details>"
    )


def doc_link(service: dict[str, Any]) -> str:
    guide, contract = service.get("guide"), service.get("contract")
    if isinstance(guide, str) and Path(guide).stem in dict(PAGES):
        return f'<a href="{Path(guide).stem}.html">Guide</a>'
    parts = []
    if isinstance(guide, str):
        parts.append(f'<a href="{REPO}/blob/main/{guide}">Guide</a>')
    if isinstance(contract, str):
        label = re.search(r"CONTRACT-\d+", contract)
        text = label.group(0) if label else "Contract"
        parts.append(f'<a href="{REPO}/blob/main/{contract}">{text}</a>')
    return " · ".join(parts) or "—"


def gaps(service: dict[str, Any]) -> str:
    found = [str(g) for g in service.get("gaps", [])]
    if not found:
        return "—"
    items = "".join(f"<li>{html.escape(g)}</li>" for g in found)
    return f"<details><summary>{len(found)}</summary><ul>{items}</ul></details>"


def providers(service: dict[str, Any]) -> str:
    found = [
        f'<a href="{provider_slug(str(p["name"]))}.html"><code>{html.escape(str(p["name"]))}</code></a> ({html.escape(str(p["host"]))})'
        for p in service.get("providers", [])
    ]
    return "<br>".join(found) or "none"


def services_body() -> tuple[str, list[tuple[str, str]]]:
    shipped, designed = counts()
    caps = [s for s in INVENTORY if s["kind"] == "capability"]
    mods = [s for s in INVENTORY if s["kind"] == "module"]
    intro = (
        f"<p>Batten ships {shipped} capabilities and designs {designed} more. This page is "
        "generated from the checked inventory, so it cannot claim a service the repository "
        "does not contain. <strong>Shipped</strong> means the code ships and CI exercises "
        "it; <strong>designed</strong> means a contract exists and no working provider does. "
        "Open the known gaps before you rely on one: several providers have not run against "
        "a real workspace or service.</p>"
    )
    cap_rows = "".join(
        f"<tr><td><strong>{html.escape(str(s['id']))}</strong><br>"
        f"<small>{html.escape(str(s['summary']))}</small></td>"
        f"<td>{('<code>%s/%s</code>' % (s['interface']['id'], s['interface']['version'])) if s.get('interface') else 'none declared'}</td>"
        f"<td>{badge(str(s['status']))}</td><td>{providers(s)}</td>"
        f"<td>{doc_link(s)}</td><td>{gaps(s)}</td></tr>"
        for s in caps
    )
    mod_rows = "".join(
        f"<tr><td><strong>{html.escape(str(s['id']))}</strong><br>"
        f"<small>{html.escape(str(s['summary']))}</small></td>"
        f"<td>{badge(str(s['status']))}</td>"
        f"<td>{'<br>'.join('<code>%s</code>' % html.escape(i) for i in s['imports']) or '—'}</td>"
        f"<td>{doc_link(s)}</td><td>{gaps(s)}</td></tr>"
        for s in mods
    )
    head = "<thead><tr>{}</tr></thead>"
    cap_head = head.format(
        "".join(
            f"<th>{h}</th>"
            for h in ("Capability", "Interface", "Status", "Providers", "Docs", "Gaps")
        )
    )
    mod_head = head.format(
        "".join(
            f"<th>{h}</th>" for h in ("Module", "Status", "Imports", "Docs", "Gaps")
        )
    )
    guides = "".join(
        f'<li><a href="{slug}.html">{html.escape(label)}</a></li>'
        for slug, label in SERVICE_PAGES
    )
    body = (
        intro
        + '<h2 id="guides">Guides</h2><p>Each guide shows how to use a capability. '
        'Its provider pages are the reference for binding it. <a href="providers.html">Providers</a> '
        "lists them all.</p>"
        + f'<ul class="guide-list">{guides}</ul>'
        + '<h2 id="capabilities">Capabilities</h2><p>An application requires a capability by '
        "interface ID and major version.</p>"
        + f'<div class="table-wrap catalog"><table>{cap_head}<tbody>{cap_rows}</tbody></table></div>'
        + '<h2 id="modules">Modules</h2><p>SDK and host machinery an application never '
        "requires.</p>"
        + f'<div class="table-wrap catalog"><table>{mod_head}<tbody>{mod_rows}</tbody></table></div>'
        + '<h2 id="request-a-service">Request a service</h2><p>Add one entry to '
        f'<a href="{REPO}/blob/main/docs/services.json">docs/services.json</a> with status '
        "<code>requested</code>, a problem statement and a proposed interface. A request claims "
        f'no code. <a href="{REPO}/blob/main/docs/SERVICES.md">SERVICES.md</a> describes the '
        "lifecycle.</p>"
    )
    return body, [
        ("guides", "Guides"),
        ("capabilities", "Capabilities"),
        ("modules", "Modules"),
        ("request-a-service", "Request a service"),
    ]


def banner_detail() -> str:
    shipped, designed = counts()
    return (
        f"Approval desk and app registry available. {shipped} capabilities ship with "
        f"{len(PROVIDERS)} providers and {designed} remain designed; see Providers and "
        "Services for each one's gaps."
    )


def nav_section(slug: str) -> str:
    """The navigation entry a page belongs under."""
    if slug == "providers" or slug in PROVIDER_SLUGS:
        return "providers"
    if slug == "services" or (slug in dict(SERVICE_PAGES) and slug != "api-reference"):
        return "services"
    if slug in ("api-reference", "deployment-schemas"):
        return "api-reference"
    if slug in dict(HOST_PAGES):
        return "hosting"
    if slug == "integrations":
        return "architecture"
    return slug


def header(slug: str) -> str:
    here = nav_section(slug)
    links = "".join(
        f'<a href="{key}.html"'
        + (' aria-current="page"' if key == here else "")
        + f">{label}</a>"
        for key, label in NAV
    )
    return f'''<a class="skip" href="#main">Skip to content</a>
<header class="site-header"><a class="brand" href="index.html">{MARK}<span>batten<span class="brand-dot">.</span></span></a>
<button class="menu-toggle" aria-expanded="false" aria-controls="site-nav">Menu <span>☰</span></button>
<nav id="site-nav" aria-label="Main navigation">{links}</nav>
<div class="header-tools"><button class="theme-toggle" aria-label="Switch color theme" title="Switch color theme">◐</button><a class="repo-link" href="{REPO}">GitHub <span>↗</span></a></div></header>
<div class="design-banner"><span class="status-dot"></span> Local runtime preview <span class="banner-detail">— {banner_detail()}</span></div>'''


def explorer() -> str:
    options = [
        (
            "tables",
            "01",
            "Tables",
            "UMF + Weft",
            "Native models and typed data access.",
        ),
        ("agents", "02", "Agents", "Tether", "Sessions and declared operation tools."),
        (
            "ontology",
            "03",
            "Ontology",
            "Arras",
            "Entities, relationships and native actions.",
        ),
        (
            "ui",
            "04",
            "Interface",
            "ux-builder",
            "Design artifacts and public client bindings.",
        ),
        (
            "sagas",
            "05",
            "Sagas",
            "UMF",
            "Upstream recovery semantics and executor binding.",
        ),
    ]
    choices = "".join(
        f'''<button class="module-choice" data-module="{key}" aria-pressed="{"true" if key in ("tables", "agents", "ui") else "false"}"><span class="module-number">{num}</span><span class="module-label"><strong>{label}</strong><span>{desc}</span></span><span class="module-provider">{provider}</span><span class="module-check" aria-hidden="true"></span></button>'''
        for key, num, label, provider, desc in options
    )
    return f"""<section class="explorer section-wrap" id="explore" aria-labelledby="explorer-title">
<div class="section-heading"><div><p class="eyebrow">COMPOSE / BIND / ASSESS</p><h2 id="explorer-title">Your application.<br>Your platform choices.</h2></div><p>Select capabilities and change the host.<br>The application’s meaning stays with it.</p></div>
<noscript><p class="explorer-note">Enable JavaScript to explore these choices, or read the composition guide below.</p></noscript><div class="explorer-grid"><div class="selection-panel"><div class="panel-top"><h3>Application capabilities</h3><span>Choose what you need</span></div>
<div class="core-choice"><span class="core-symbol">▥</span><span><strong>Batten core</strong><small>Contracts · permissions · lifecycle</small></span><span class="always">Always included</span></div>
<div role="group" aria-label="Optional application capabilities">{choices}</div>
<div class="host-controls"><h3>Hosting environment</h3><div class="host-switch" role="group" aria-label="Hosting environment"><button data-host="local" aria-pressed="true">Local</button><button data-host="standalone" aria-pressed="false">Standalone</button><button data-host="embedded" aria-pressed="false">Embedded</button></div>
<label class="placement-label" for="placement">Execution placement <select id="placement"><option value="in-process">In process</option><option value="child-process" selected>Child process</option><option value="remote-worker">Remote worker</option></select></label></div></div>
<div class="composition-panel"><div class="composition-top"><span class="eyebrow">ILLUSTRATIVE COMPOSITION</span><span class="preview-pill">Design explorer</span></div>
<div class="composition-app"><span class="app-icon">↗</span><div><span>APPLICATION INTENT</span><h3>AI review queue</h3><p>One declaration. Explicit bindings.</p></div></div>
<div class="connecting-line" aria-hidden="true"></div><div class="capability-chips" id="capability-chips"></div>
<div class="connecting-line" aria-hidden="true"></div><div class="host-preview"><span class="host-glyph" aria-hidden="true">▤</span><div><span id="host-label">LOCAL HOST</span><strong id="host-description">Develop with explicit local resources.</strong><p id="ownership-description">Fabricated identity · owned resources</p></div></div>
<div class="composition-summary" role="status" aria-live="polite" aria-atomic="true"><span class="status-dot"></span><p id="composition-summary"></p></div>
<p class="explorer-note" id="explorer-note">An architecture illustration, not a running application or a compatibility check.</p><p class="explorer-note">Databricks is a platform choice, separate from these hosting patterns: <a href="hosting-databricks.html">host on Databricks</a>.</p>
<a class="text-link" href="composition.html">Understand composition <span>↗</span></a></div></div></section>"""


def home(body: str, provenance: str) -> str:
    platforms = [
        ("UMF", "Models, actions & saga semantics", "01"),
        ("Weft", "Query compilation", "02"),
        ("Arras", "Ontology capabilities", "03"),
        ("Tether", "Agent execution", "04"),
        ("ux-builder", "UI design & tooling", "05"),
    ]
    strip = "".join(
        f'<a href="integrations.html"><span>{num} /</span><strong>{name}</strong><small>{desc}</small></a>'
        for name, desc, num in platforms
    )
    shipped, designed = counts()
    names = ", ".join(
        str(s["id"]).replace("-", " ")
        for s in INVENTORY
        if s["kind"] == "capability" and s["status"] == "shipped"
    )
    return f"""<main id="main"><section class="hero section-wrap"><div class="hero-copy"><p class="eyebrow"><span class="tiny-cross">+</span> A NOVIRHYZA APPLICATION SDK</p>
<h1>Declare the app.<br><em>Govern the fleet.</em></h1><p class="hero-description">Compose data, actions, agents and interfaces.<br>Batten’s design packages deep declarative services into a qualified runtime, built for shared operation and governed upgrades.</p>
<div class="hero-actions"><a class="button primary" href="providers.html">Browse the providers <span>↗</span></a><a class="button secondary" href="example-approval-desk.html">Get started <span>↗</span></a></div>
<div class="hero-footnote"><span class="footnote-rule"></span>Declarative by default. Typed code where it counts.</div></div>
<div class="hero-visual" aria-label="Application declarations connect through Batten to a chosen host"><div class="visual-meta"><span>THE APPLICATION, AS INTENT</span><span>01—03</span></div>
<div class="intent-card"><span class="intent-kind">UMF / APPLICATION</span><h2>review_queue</h2><div class="intent-row"><span>models</span><strong>Review</strong></div><div class="intent-row"><span>actions</span><strong>ApproveReview</strong></div><div class="intent-row"><span>agents</span><strong>RecommendReview</strong></div><div class="intent-row"><span>interface</span><strong>Review screen</strong></div></div>
<div class="visual-connector"><span></span><span class="connector-label">explicit capability bindings</span><span></span></div><div class="batten-bar">{MARK}<strong>batten core</strong><span>+ selected modules</span></div><div class="host-branch"><span></span><span></span><span></span></div><div class="host-trio"><span>Local</span><span>Standalone</span><span>Embedded</span></div><p class="visual-caption">Same application intent. Different host bindings.</p></div></section>
{providers_home()}
<section class="platform-strip" aria-label="Platform responsibilities">{strip}</section>
<section class="section-wrap services-teaser" aria-labelledby="services-title"><p class="eyebrow">WHAT SHIPS</p><h2 id="services-title">{shipped} capabilities. Every gap listed.</h2><p>Shipping today: {names}. {designed} more stay designed until a provider exists. The catalog is generated from the repository's checked inventory.</p><div class="hero-actions"><a class="button primary" href="services.html">Browse the services <span>↗</span></a><a class="button secondary" href="architecture.html">Read the architecture <span>↗</span></a></div></section>
<section class="section-wrap preview-section" aria-labelledby="release-title"><p class="eyebrow">ALPHA / {VERSION}</p><h2 id="release-title">Run the local approval desk.</h2><p>Submit, revise and independently approve requests through native UMF and Weft on PostgreSQL 18. Open the visual app registry and follow decisions through durable receipts and local telemetry.</p><p>Python 3.11 to 3.13 · Local development identities · Fabricated data. Batten ships standalone: it depends on UMF, Weft and pgserver only. Production identity beyond the Databricks Apps proxy and a shared multi-host fleet remain roadmap work. Each provider page records what has run on a workspace.</p><div class="hero-actions"><a class="button primary" href="{REPO}/blob/main/README.md#install-and-run-the-example">Install {VERSION} ↗</a><a class="button secondary" href="{REPO}/releases">Releases ↗</a></div></section>
<section class="principles section-wrap"><div><p class="eyebrow">A DELIBERATE FOUNDATION</p><h2>A small core.<br>Room to compose.</h2></div><div class="principle-grid"><article><span class="principle-index">01 / NATIVE MEANING</span><h3>Build on the platform.</h3><p>Use UMF models and actions, Weft queries, Arras ontology and Tether agents through their public boundaries.</p></article><article><span class="principle-index">02 / EXPLICIT CAPABILITIES</span><h3>Bring what the app needs.</h3><p>Select modules independently. Keep optional platform dependencies out of applications that do not use them.</p></article><article><span class="principle-index">03 / GOVERNED FLEETS</span><h3>Operate a shared fleet.</h3><p>Share declarative services with explicit identity, limits and lifecycle. Qualify runtime upgrades against application evidence.</p></article></div></section>
{explorer()}
<section class="ux-section section-wrap"><div class="ux-copy"><p class="eyebrow">GOOD INTERFACES, BY DESIGN</p><h2>Make room<br>for the experience.</h2><p>ux-builder owns the design workflow, blueprint, components and themes. Batten’s proposed binding connects that experience to native models and governed operations.</p><a class="text-link" href="integrations.html">Explore the UI boundary <span>↗</span></a></div><div class="review-illustration" aria-label="Illustrative review screen, not an implemented Batten application"><div class="review-top"><span><i></i> Review workspace</span><span>ILLUSTRATION</span></div><div class="review-body"><div class="review-sidebar"><span class="skeleton wide"></span><span class="review-nav active">Review queue <b>→</b></span><span class="review-nav">Activity</span><span class="review-nav">Settings</span></div><div class="review-content"><span class="review-eyebrow">REVIEW / FABRICATED EXAMPLE</span><h3>A decision, with context.</h3><div class="recommendation"><span>✧ Recommendation</span><p>Review the proposed change before approval.</p></div><div class="review-fields"><span>Declared action</span><strong>ApproveReview</strong><span>Authority</span><strong>Checked by the host</strong></div><div class="illustrative-button">Review and confirm <span>↗</span></div></div></div><div class="review-footer">Native meaning <span>→</span> Typed operation <span>→</span> Host authorization</div></div></section>
<section class="reading section-wrap"><p class="eyebrow">FOLLOW THE THINKING</p><div class="reading-grid"><a href="composition.html"><span>01 / AUTHORING</span><h3>Compose an application <b>↗</b></h3><p>Capabilities, declarations and assessment before effects.</p></a><a href="hosting.html"><span>02 / HOSTING</span><h3>Choose an environment <b>↗</b></h3><p>Separate hosting, provider selection and process placement.</p></a><a href="architecture.html"><span>03 / BOUNDARIES</span><h3>Inspect the architecture <b>↗</b></h3><p>Public interfaces, lifecycle and qualification.</p></a></div></section>
<section class="overview-text section-wrap"><details><summary>Read the product overview</summary><div class="prose">{body}</div></details>{provenance}</section></main>"""


def article(
    slug: str, title: str, body: str, toc: list[tuple[str, str]], provenance: str
) -> str:
    aside = "".join(
        f'<a href="#{anchor}">{html.escape(label)}</a>' for anchor, label in toc
    )
    if slug in PROVIDER_SLUGS:
        back, eyebrow = ("providers.html", "← Batten / Providers"), "PROVIDER"
        onward = ("providers.html", "Compare all providers")
    else:
        back, eyebrow = (
            ("index.html", "← Batten / Design guide"),
            "THE APPLICATION SDK, EXPLAINED",
        )
        onward = ("index.html#explore", "Explore the composition")
    return f'''<main id="main" class="article-main section-wrap"><div class="article-heading"><a class="back-link" href="{back[0]}">{back[1]}</a><p class="eyebrow">{eyebrow}</p><h1>{html.escape(title)}</h1></div>
<div class="article-grid"><article class="prose">{body}{provenance}<a class="button secondary article-next" href="{onward[0]}">{onward[1]} <span>↗</span></a></article><aside class="on-this-page"><span>ON THIS PAGE</span>{aside}<a class="aside-record" href="{REPO}/tree/main/docs/helix">Open design records ↗</a></aside></div></main>'''


def build() -> None:
    check_provider_pages()
    OUT.mkdir(exist_ok=True)
    shutil.copytree(SITE / "assets", OUT / "assets", dirs_exist_ok=True)
    for slug, _ in PAGES:
        if slug in GENERATED:
            title, (body, toc) = (
                ("Services", services_body())
                if slug == "services"
                else ("Providers", providers_body())
            )
            provenance = (
                f'<details class="sources"><summary>Read the design sources <span>↗</span></summary>'
                f'<ul><li><a href="{REPO}/blob/main/docs/services.json">services</a></li></ul></details>'
            )
            content = article(slug, title, body, toc, provenance)
        else:
            source = (GUIDE / f"{slug}.md").read_text()
            heading = re.search(r"^# (.+)$", source, re.M)
            if heading is None:
                raise ValueError("Missing guide heading")
            title = heading.group(1)
            body, toc = markdown(source)
            if slug in PROVIDER_SLUGS:
                body = (
                    glance(PROVIDER_SLUGS[slug], doc_link)
                    + body
                    + provider_record(PROVIDER_SLUGS[slug])
                )
            content = (
                home(body, sources(source))
                if slug == "index"
                else article(slug, title, body, toc, sources(source))
            )
        full_title = (
            "Batten — Declare the app. Govern the fleet."
            if slug == "index"
            else f"{title} — Batten"
        )
        output = f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">{social_metadata(slug, full_title)}<meta name="theme-color" content="#f7f6f0"><title>{html.escape(full_title)}</title><link rel="icon" href="assets/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="assets/site.css"><script src="assets/site.js" defer></script></head><body>{header(slug)}{content}<footer class="site-footer section-wrap"><a class="brand" href="index.html">{MARK}<span>batten.</span></a><p>Part of the <a href="https://documentdrivendx.github.io/novirhyza/">Novirhyza</a> family.<br>MIT OR Apache-2.0 · Copyright Synaptiq</p><div><a href="{REPO}">Source ↗</a><a href="{REPO}/tree/main/docs/helix">Design records ↗</a><a href="integrations.html">Platform libraries</a><a href="deployment-schemas.html">Schemas</a><a href="entitlements.html">Resource entitlements</a><a href="about.html">How this guide is made</a></div></footer></body></html>'''
        (OUT / f"{slug}.html").write_text(output)
    (OUT / ".nojekyll").touch()
    print(f"Built {len(PAGES)} source-checked pages into {OUT}")


def social_metadata(slug: str, title: str) -> str:
    url = PUBLIC_URL + ("" if slug == "index" else f"{slug}.html")
    image = PUBLIC_URL + "assets/social-preview.png"
    values = {
        "description": DESCRIPTION,
        "og:title": title,
        "og:description": DESCRIPTION,
        "og:type": "website",
        "og:site_name": "Batten",
        "og:url": url,
        "og:image": image,
        "og:image:type": "image/png",
        "og:image:width": "1200",
        "og:image:height": "630",
        "og:image:alt": "Batten — Declare the app. Govern the fleet. Local runtime preview.",
        "twitter:card": "summary_large_image",
        "twitter:title": title,
        "twitter:description": DESCRIPTION,
        "twitter:image": image,
        "twitter:image:alt": "Batten — Declare the app. Govern the fleet. Local runtime preview.",
    }
    tags = [f'<link rel="canonical" href="{url}">']
    tags.extend(
        f'<meta {"property" if key.startswith("og:") else "name"}="{key}" content="{html.escape(value, quote=True)}">'
        for key, value in values.items()
    )
    return "".join(tags)


if __name__ == "__main__":
    if "--pages" in sys.argv:
        print(
            json.dumps({"pages": [s for s, _ in PAGES], "generated": sorted(GENERATED)})
        )
    else:
        build()
