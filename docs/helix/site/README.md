# Batten microsite

The microsite turns the design guide pages in `docs/helix/guide/developer/` into a
static site. The home page is stamped with the package version from
`packages/batten/pyproject.toml`.

From the repository root, with Python 3.11 or later and its standard library. The builder reads `tomllib`, so the macOS system `python3` (3.9) fails; use a newer interpreter such as one from Homebrew or `uv`:

```sh
python3 docs/helix/site/build.py
python3 docs/helix/site/verify.py
python3 -m http.server 8814 --bind 127.0.0.1 --directory docs/helix/site/dist
```

Open `http://127.0.0.1:8814/`. Generated output lives in `dist/`, which Git ignores.
All links and assets are relative so the output can be served beneath a project
prefix. No runtime CDN, backend, analytics or external font is required.
`verify.py` checks generated routes, local assets, fragments, social metadata and
the version stamp. Do not hand-edit generated HTML.

The Services and Providers pages are generated from `docs/services.json`, so they cannot claim a service
the repository does not contain, and the guides for each capability are published beside them. Each provider in
the inventory has a page, `docs/helix/guide/developer/provider-<name>.md`, with one comment line each for
`provider`, `store` and `evidence` that feed the Providers table. The build fails when a provider has no page,
when a provider page has no inventory entry, or when a shipped capability is missing from the Providers
categories in `build.py`. The page adds a fact table and the inventory's tests and gaps from the inventory and source tree. Guides
use a small Markdown subset (headings, paragraphs, one-level lists, tables, fenced code, code
spans, bold, italics and links), rendered by `mdlite.py`, which refuses anything else. A guide
link to another guide, a repository file or a generated page resolves; a dangling one fails the
build. `python3 scripts/check_docs.py`, part of `scripts/check.py`, also fails on broken links in
any tracked Markdown, duplicate contract IDs, stale generated tables in `docs/SERVICES.md` and
guides that never reach the site.

Each guide page lists the design documents it draws on in `helix:source` comments;
the build fails if a cited file is missing. The module/host controls on the home
page illustrate the design and make no service calls.

## GitHub Pages

The public site is https://documentdrivendx.github.io/batten/. The Pages workflow
builds and verifies the site on pull requests and publishes it on pushes to `main`.
