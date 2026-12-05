import json
from pathlib import Path

import build
import check_docs
import mdlite
import pytest
import services_docs

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def keep_the_site_resolver():
    kept = mdlite.resolver
    yield
    mdlite.resolver = kept


def write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return Path(name)


def test_the_repository_documentation_is_consistent():
    assert check_docs.problems(ROOT) == []


def test_broken_relative_links_are_found_and_code_fences_are_ignored(tmp_path: Path):
    write(tmp_path, "docs/real.md", "# real\n")
    files = [
        write(
            tmp_path,
            "docs/a.md",
            "[ok](real.md) [web](https://x.example) [gone](missing.md#top)\n"
            "```\n[ignored](nothing.md)\n```\n",
        )
    ]
    assert check_docs.broken_links(tmp_path, files, set()) == [
        "docs/a.md: broken link missing.md#top"
    ]
    page = write(tmp_path, "docs/b.md", "[s](services.html)")
    assert check_docs.broken_links(tmp_path, [page], {"services"}) == []
    assert check_docs.broken_links(tmp_path, [page], set()) != []


def test_contract_ids_must_be_unique_and_match_file_names(tmp_path: Path):
    folder = "docs/helix/02-design/contracts/"
    for name, ident in (
        ("CONTRACT-001-a.md", "CONTRACT-001"),
        ("CONTRACT-001-b.md", "CONTRACT-001"),
        ("CONTRACT-002-c.md", "CONTRACT-009"),
    ):
        write(tmp_path, folder + name, f"---\nddx:\n  id: {ident}\n---\n")
    write(tmp_path, folder + "CONTRACT-003-d.md", "no front matter")
    found = check_docs.contract_ids(tmp_path)
    assert "CONTRACT-001 is used by CONTRACT-001-a.md and CONTRACT-001-b.md" in found
    assert any("CONTRACT-002-c.md" in line and "CONTRACT-009" in line for line in found)
    assert "CONTRACT-003-d.md: no ddx id" in found


def test_the_generated_tables_follow_the_inventory():
    services = json.loads((ROOT / "docs/services.json").read_text())["services"]
    page = (ROOT / "docs/SERVICES.md").read_text()
    assert services_docs.apply(page, services_docs.render(services)) == page
    stale = page.replace("| headless-browser |", "| headless-browser-old |")
    assert services_docs.apply(stale, services_docs.render(services)) == page
    with pytest.raises(SystemExit):
        services_docs.apply("no markers", services_docs.render(services))


def test_the_check_script_is_wired_into_the_check_recipe():
    recipe = (ROOT / "scripts/check.py").read_text()
    assert "check_docs.py" in recipe and "check_services.py" in recipe
    assert (ROOT / "docs/helix/site/mdlite.py").is_file()


def test_every_published_guide_renders_without_unsupported_markup():
    for slug, _ in build.PAGES:
        if slug in build.GENERATED:
            continue
        html, _ = build.markdown((build.GUIDE / f"{slug}.md").read_text())
        assert "<p>- " not in html and "<p>| " not in html and "```" not in html
        assert "**" not in html.replace("<code>", "").split("<pre>")[0]


def test_the_renderer_handles_lists_tables_code_and_inline_markup():
    mdlite.resolver = lambda url: url
    html, toc = mdlite.markdown(
        "# T\n\nIntro with `code`, **bold**, *em* and [a link](https://x.example).\n\n"
        "## Part one\n\n- first\n  continued\n- second\n\n1. one\n2. two\n\n"
        "| A | B |\n|---|---|\n| `x` | y |\n\n```python\nprint('<hi>')\n```\n\n### Sub\n"
    )
    assert toc == [("part-one", "Part one")]
    assert "<code>code</code>" in html and "<strong>bold</strong>" in html
    assert "<em>em</em>" in html and 'href="https://x.example"' in html
    assert "<li>first continued</li>" in html and "<ol><li>one</li>" in html
    assert "<th>A</th>" in html and "<td><code>x</code></td>" in html
    assert "&lt;hi&gt;" in html and '<h3 id="sub">' in html


@pytest.mark.parametrize(
    "bad",
    [
        "```\nnever closed",
        "| A | B |\n| x | y |",
        "- item\n  - nested\n- again",
    ],
)
def test_the_renderer_refuses_markup_it_cannot_render(bad: str):
    mdlite.resolver = lambda url: url
    with pytest.raises(ValueError):
        mdlite.markdown(bad)


def test_guide_links_resolve_to_pages_or_repository_files_and_never_dangle():
    mdlite.resolver = build.resolve
    html, _ = mdlite.markdown(
        "[page](messaging.md#declare) [spec](../../02-design/contracts/CONTRACT-007-messaging.md)"
        " [catalog](services.html)"
    )
    assert 'href="messaging.html#declare"' in html
    assert "/blob/main/docs/helix/02-design/contracts/CONTRACT-007-messaging.md" in html
    assert 'href="services.html"' in html
    for dangling in ("nope.md", "../../02-design/contracts/CONTRACT-008-x.md"):
        with pytest.raises(ValueError):
            build.resolve(dangling)
