---
ddx:
  id: SD-018
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-025
      kind: informed_by
    - id: CONTRACT-029
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: ADR-019
      kind: informed_by
    - id: SD-007
      kind: informed_by
---

# SD-018: Rendering a page at an address a person types

**Status**: Proposed. Nothing in it is built. The service inventory lists it as a `requested`
capability (`browser-open-addresses`, `batten.browser.open/1`), with this design as its
record.

## 1. Why

`batten.browser/1` (CONTRACT-025) renders a page from an operator-approved source: exact
hostnames and path prefixes, with no wildcard that means "any". Version 1 also leaves out
scripted interaction and scraping. ADR-019 accepts one residual risk: a renderer exploit runs
as the host's own user, next to the host's credentials. It accepts that risk *because* the
operator chose hosts whose content they are willing to run.

The first consumer is UX Builder Studio. Its brand capture asks a person for their
organisation's website, and reads the brand from it:

- it opens the page at desktop size and waits for it to settle;
- it clicks a cookie-consent button if one covers the page;
- it runs a script in the page that reads computed colours, fonts, corner radii and CSS
  custom properties, and marks the logo element;
- it takes three pictures: the first screen, the logo element alone, and a taller picture of
  the page (at most 2,000 pixels);
- it fetches the site's web manifest for its theme colours;
- it notices when a site turns automated browsers away, and says so instead of reading the
  refusal page as the brand.

The studio does this today with Playwright in its own process. On Databricks it runs a
bundled Chromium with the browser sandbox off, inside the same container as the studio's own
credentials. That is the risk ADR-019 describes, with the one mitigation removed: the
address is anyone's choice, so its content is too.

## 2. What does not change

- CONTRACT-025 sources and their rules stay as they are. This is a separate kind of source,
  with its own declaration, binding and permission.
- The three request filters of ADR-019 still apply to every request: name resolution in the
  browser, the host's proxy that resolves names itself and pins the address, and
  interception of each request.
- A render still carries no credential, no cookie from an earlier render and no secret.
- An app declares; the operator approves. A declaration never grants.

## 3. Design

### 3.1 What an open source allows, and what it never does

A declared **open source** accepts an address as an input of the call, typed by the signed-in
person. The host normalises it (scheme, punycode host, no user info, no fragment) and then
holds every request of the render to these rules:

- `https` only, on port 443. An `http` address is tried once as `https` and refused if that
  fails (open question 1).
- The host's own resolver must return only public unicast addresses for the name. That rules
  out loopback, private, link-local, carrier-grade NAT, multicast, cloud metadata, and the
  IPv4-mapped or decimal forms of any of them. The connection goes to the address checked,
  never a fresh lookup. This is ADR-019's second filter, with "approved hosts" replaced by
  "any public host".
- Every redirect, frame and subresource is checked by the same rules. There is still no
  `file:`, `data:` with script, `blob:`, `ftp:` or `javascript:`.
- Downloads, pop-ups, permission prompts, WebSockets, workers and service workers are refused,
  as CONTRACT-025's provider already refuses some of them.
- No cookie, storage or cache survives the render. Each render gets a fresh browser and
  profile (CONTRACT-025 rule 2).

### 3.2 Where it runs: never beside the host's credentials

An open source must run in an **isolated placement**: a renderer that holds nothing worth
stealing, reached by the host only through the existing `Sandbox` calls (`render`, `kill`).
ADR-019 already allows "another operator `Sandbox` behind the same two calls". This design
requires one for open sources.

| Host | Isolated placement |
| --- | --- |
| Local | the browser runs as a separate OS user with no access to the host's files, or in a container where one is available |
| Databricks | a separate **render App**, which the operator deploys, with no resources, no secrets, no database, no forwarded user token and a service principal with no grants. The host reaches it over the Apps proxy with the host's own identity. The render App runs the same provider and filters |

Admission refuses an open source bound to the in-process placement. The one exception is a
logged local-development opt-in on a loopback host, which the binding must name.

The render App's own outbound traffic still goes through the filters in §3.1. It doesn't rely
on Databricks network policy.

### 3.3 Readers: scripted reads, admitted like hooks

A render may run one **reader**: an ES module the release carries, which the operator admits
by SHA-256 exactly as it admits a hook (SD-007 §2). The provider runs it after load:

- in an isolated JavaScript world, created through the debugging protocol, so the page's own
  scripts can't see or replace it;
- with a time limit and a result of at most 256 KiB of JSON;
- with three abilities: read the page (DOM, computed styles, `document.fonts`), mark at most
  one element for an element picture, and scroll the window;
- with one interaction: click a button whose accessible name matches one of the patterns the
  declaration lists under `consent`, at most once. A click that starts a navigation to another
  document is cancelled.

A reader can't type, submit a form, open a window or start a navigation. Its result is data,
and the hook treats it as untrusted.

### 3.4 The call

```text
browser.open(context, source, address, *, viewport, settle_ms,
             pictures=("first_screen", "element", "page"), page_max_height, manifest=True)
-> {final_host, status, title, pictures, reader_result, manifest, refusal_hints}
```

- `final_host` is the host after redirects, without path or query.
- `pictures` are PNG bytes, each within the output cap. `page` is clipped to
  `page_max_height`, which the binding caps.
- `manifest` is the site's web manifest, fetched through the same filters, as JSON up to
  64 KiB, or `null`.
- `refusal_hints` holds the status code and the page title, so the app can tell a refusal page
  from a site. Deciding that is the app's.

For a TypeScript hook this is the `browser` entry SD-007 §5 plans, with an `open` method.

### 3.5 Limits

CONTRACT-025's limits apply. Open sources add:

- a per-person rate (default 10 renders an hour) and a per-app rate;
- at most one render at a time per person, and an operator-wide cap;
- a total-bytes cap per render, counting every response.

### 3.6 Permission, audit and abuse

- The source is a ledger request `browser/open/<source>`, external class. Its approval records
  the placement it was approved with. Changing the placement needs a new approval.
- Audit records the app, source, person, `final_host`, outcome, bytes and duration. It never
  records the path, query, page content, reader result or pictures. Keeping the host name lets
  an operator see abuse. The binding may turn it off.
- Repeated refusals from one person raise CONTRACT-025's operator alert. The operator can
  suspend one person's or one app's open renders.
- The host can't be used as a scanner of private networks (§3.1). It could still be pointed at
  public sites at a person's request. The rates bound that, and the audit names who did it.

### 3.7 Things it doesn't do

- Render HTML or SVG that the app supplies. The studio also draws an uploaded SVG logo in a
  browser to measure its colours. That is app-supplied content, which CONTRACT-025 leaves for
  a later version with script and network off. A hook can rasterise an SVG without a browser.
- Sign in to a site, keep a session between renders, or pass a person's cookies.
- Get past a site's bot checks. If a site refuses, the answer says so.

## 4. Alternatives considered

- **Approve each website as a CONTRACT-025 source.** That's safe, but every new organisation
  would wait for an operator, and the point of brand capture is that a person names the site.
- **Run open renders in the host's own placement, as the studio does today.** That puts the
  most dangerous content next to the host's credentials, with nothing chosen by the operator.
- **A third-party screenshot service.** It hands the address, and the person's interest in it,
  to another party, and it can't run the admitted reader. It stays possible as a `Sandbox`
  behind the same calls, qualified by the same conformance suite.

## 5. Slices

1. The open source on the local host, in a separate-user placement: the address rules,
   pictures and manifest, with the conformance cases below. Cases: names that resolve to every
   blocked range; a rebind between check and connect; a redirect to a private address; a
   subresource and an iframe on a private address; `http` downgrade; a download; a pop-up; a
   page that never settles; and a check that the renderer's environment, files and the
   metadata address hold nothing the host has.
2. Readers: admission by digest, the isolated world, element pictures, scrolling and the
   consent click. Cases: a page that tries to read or replace the reader's result; a reader
   that tries to navigate, type or open a window.
3. The Databricks render App placement.
4. `open` in the TypeScript hook capability table.

## 6. Depends on

- `batten.browser` and `batten.chromium` (built) for the provider and filters.
- SD-007 slice 2 for the TypeScript entry.

## 7. Open questions

1. Many small organisations still serve some pages over `http`. Should an operator be able to
   allow `http` on port 80 for open sources, with the same address rules?
2. Is a separate OS user a strong enough local placement, or should slice 1 require a
   container where one exists?
3. Should the reader's consent patterns be fixed by Batten (a short list of "accept" words in
   common languages), rather than declared by the app?
4. Should `final_host` be kept in audit by default, or only when the operator asks?
