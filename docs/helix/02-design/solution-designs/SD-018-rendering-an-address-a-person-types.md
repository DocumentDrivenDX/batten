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
    - id: CONTRACT-040
      kind: informed_by
---

# SD-018: Reading a website a person names

**Status**: Proposed. Nothing in it is built. It recommends reading the site with the public-fetch
connection (CONTRACT-029), and putting off the browser renderer this record first proposed.
Section 5 keeps what a renderer would need.

## 1. The need

The first consumer is UX Builder Studio. Its brand capture asks a person for their organization's
website and suggests palettes, fonts and a control style from it. The person then picks one of
three suggestions, adjusts it, or starts from a logo file instead.

Today the studio opens the page with Playwright in its own process. On Databricks that is a bundled
Chromium with its sandbox off, in the same container as the studio's credentials. ADR-019 accepts a
renderer beside the host's credentials *because* the operator chose the hosts. Here a person chooses
them, so that reason is gone, and the studio's own capture has to change whatever Batten decides.

What the studio uses from a capture:

| Used | Weight in the colour ranking | Needs a browser |
| --- | --- | --- |
| Button colours, by the area each covers | 6 | For computed values and areas; the rules are in the stylesheets |
| Logo | 5 | No, when it is an SVG or PNG |
| Screenshot of the first screen | 4 | Yes |
| Link colours, `theme-color` | 3 each | No, apart from computed values |
| Web manifest | 2 | No |
| Header, headings, custom properties | 1.5 or less | No, apart from computed values |
| Fonts, button corner radius | not ranked | No, apart from computed values |

## 2. Recommendation: a public fetch, read by a hook

The host already has the one connection this needs. CONTRACT-029's public-fetch connection lets an
approved application `GET` any public `https` host. The host keeps the address rule, an isolated
transport, one answer for every unreachable name, a rate, no credentials, and audit of the host only.

The operation's hook:

1. fetches the page, and follows each redirect as a fetch of its own;
2. fetches the stylesheets, the web manifest and the logo it links to, at most 16 requests;
3. reads colours, fonts and corner radii from the rules that match the page's buttons, links, header
   and headings, resolving custom properties;
4. returns the findings as data. Nothing from the site runs, in the hook or in the browser.

The page, stylesheets and logo are untrusted input to a parser, inside the hook's process
(SD-007). A logo is shown as an image, never as markup.

### 2.1 What it gives, tried

The studio's browser capture and a rough fetch-only reader, both feeding the studio's own ranking,
ran on twelve public sites, once, from one laptop:

| Result | Sites |
| --- | --- |
| Read without a browser | 9 of 12 |
| Not read: the page was over the default 1 MiB response limit | 2 |
| Not read: the site refused the fetch (`403`) | 1 |
| Of the 9, same leading colour as the browser | 6 |
| Of the 9, same body font | 7 |
| Of the 9, a logo file found | 9 |

The button corner radius was often wrong. The reader was a trial, not the hook that would ship, and
twelve sites show that the approach is workable, not how often it succeeds.

### 2.2 What is lost

- **Computed styles.** The reader approximates the cascade. It misses styles set by script and gets
  some corner radii wrong.
- **Pages built by script.** A page that is an empty shell until its script runs gives little beyond
  its `theme-color`, manifest and logo.
- **The screenshot**: the picture shown to the person as a record of what was read, and its part in
  the ranking.
- **The area a colour covers.** Every button counts the same.
- **Sites that turn away anything but a browser.** Some also refuse the studio's browser today.

The studio covers these by saying what it could not read and offering the logo file, which it does
already. A person confirms every suggestion.

### 2.3 What Batten needs for it

- **`fetch` in the TypeScript hook table.** The public-fetch connection exists, but only a Python
  hook can call it: the table has `egress.request`, which that connection refuses. The addition is
  `connection(id).fetch(url, {headers})`, passed to `Connection.fetch` with no new rule.
- **A size that fits the hook.** A reply to a hook is one message of at most 1 MiB by default, and a
  body grows when it is written as JSON. So a body near CONTRACT-029's own 1 MiB limit does not
  fit. `fetch` answers `egress_limit` for it, and never a cut body.

A rate per person stays the application's: CONTRACT-029 counts per connection and process.

## 3. What does not change

CONTRACT-025, ADR-019 and CONTRACT-029's rules. No service is added to the inventory.

## 4. Slices

1. `fetch` in the hook table on the local host. Tests: CONTRACT-029's public-fetch cases through a
   hook; `request` on the public connection stays `invalid_request`; a body too large for the hook is
   `egress_limit`; a private name and a missing one give the hook the same answer.
2. The same on the Databricks host, once it runs hooks from a release (SD-007 slice 3). Until then a
   deployed studio cannot capture this way.

## 5. If a renderer is wanted later

A renderer is worth its cost only if a second consumer appears, or if captures by fetch prove too
poor in use. It would need all of these, and none is proposed for building now:

- **Amended records.** CONTRACT-025 excludes scripted interaction and scraping, and ADR-019's
  accepted risk rests on operator-chosen hosts. Reading computed styles and clicking a consent
  button reverses both. That takes an amendment to ADR-019 and a new version of CONTRACT-025.
- **An isolated placement.** Never beside the host's credentials. Locally, CONTRACT-040's runner
  (namespaces on Linux, `sandbox-exec` on macOS) is the starting point, in place of a separate OS
  user. But that runner denies all network, and Linux does not yet confine the host user's files.
  A renderer needs one way out, to the filtering proxy. On Databricks it is a separate render App with
  no resources, secrets or grants.
- **A caller rule.** The render App answers only the host's own service principal, and refuses every
  other identity the Apps proxy forwards, or it is an open renderer for the workspace.
- **CONTRACT-029's public-fetch rules by reference**, for the address, the approval, the rate and the
  audit. That includes one answer for a private name and a missing one. The status and title of a
  refusal page are returned only after a public host has answered.
- **A bounded reader.** An admitted module in an isolated world that reads, scrolls, marks one element
  and clicks at most one consent button.
- **A shown provider.** No host process has rendered in a Databricks App yet, even for approved
  sources.

## 6. Alternatives considered

- **The renderer now.** The most faithful capture, at the cost of a second App, a new class of trust
  and two amended records, for one consumer.
- **Each website approved as a CONTRACT-025 source.** Safe, but every new organization waits for an
  operator.
- **A third-party screenshot service.** It hands the address, and the person's interest in it, to
  another party.
- **A logo file only.** No network at all, and it stays as the fallback. It gives no fonts, page
  colours or control style.

## 7. Open questions

1. **Does Batten render arbitrary public sites, or does brand capture go through public fetch?**
   Recommended: public fetch, with the renderer put off until section 5's condition is met.
2. **Should `http` be allowed?** Recommended: no. CONTRACT-029 is `https` only. A person who types an
   address with no scheme gets `https`.
3. **Who fixes the consent-button patterns, if a renderer is built?** Recommended: Batten, as a short
   fixed list. A public fetch needs none.
4. **Should audit keep the final host?** Recommended: yes, always, as CONTRACT-029 does for each
   fetch.
