---
ddx:
  id: CONTRACT-025
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
  schemas:
    - id: batten.browser.settings
      version: "0.1.0"
      title: Headless browser requirement settings
      path: docs/helix/02-design/schemas/headless-browser.schema.json
      schemaFormat: json-schema
---

# CONTRACT-025: Headless browser

**Contract ID**: CONTRACT-025
**Type**: host capability, design only
**Version**: 0.1.0; capability `batten.browser/1`
**Related**: brand capture, PDFs and previews; CONTRACT-003/004

## Purpose

Render a page or document and return a screenshot or PDF.

## Scope and Boundaries

Version 1 is rendering a declared URL or supplied HTML to PNG or PDF with a bounded time and size. Scripted interaction, login flows and scraping are outside version 1. Fetching a URL is an outbound call and follows `batten.network.egress/1`.

This is a first design. Names of client functions are proposed and nothing here is built.

## Normative Surface

`headless-browser.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.browser, version: '1'}`. `sources` lists declared render sources, each optionally naming an egress connection; `formats` lists `png`, `pdf` or both. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.browser.render(context, source, *, format, viewport=None)` returns bytes and metadata. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. A page may load only from hosts of the named egress connection; others are blocked.
2. Rendering runs isolated, with no host credential and no access to the host's network.
3. Time and output size are capped by the host.
4. Rendered output is returned, not stored; storage is `batten.storage.objects/1`.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Source not declared | `unknown_source` | No |
| Blocked request | `egress_refused` | No |
| Timeout or size | `render_limit` | Caller decides |
| Renderer unavailable | `unavailable` | Yes |

## Open Questions

1. Which renderer is the first provider.
2. Whether HTML supplied by the application is allowed, given script execution.
