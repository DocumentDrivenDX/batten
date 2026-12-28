---
ddx:
  id: SD-047
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-001
      kind: informed_by
    - id: ADR-008
      kind: informed_by
    - id: ADR-023
      kind: informed_by
    - id: ADR-024
      kind: informed_by
    - id: ADR-025
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-017
      kind: informed_by
    - id: SD-038
      kind: informed_by
    - id: SD-043
      kind: informed_by
    - id: SD-048
      kind: informed_by
---

# SD-047: A Batten host without Databricks

**Status**: Accepted by the owner on 2026-12-25 (item 656: `"Yes, build it in this order"`).
Nothing described for the host without Databricks is built. [SD-043](SD-043-the-host-binds-an-applications-model-and-secrets.md)
is accepted for `model` and `secrets` on the Databricks host. [SD-038](SD-038-a-host-on-a-container-platform.md),
SD-039, and SD-040 remain proposals.

Basis: read-only inspection of `origin/main` at `a45f4eb8` and vendor documentation (2026-12-25),
recorded in `batten-outside-databricks.md` (fourth version) and its fact files
(`batten-outside-databricks-inventory.md`, `model-gateways.md`, `governed-tables.md`,
`provider-seams.md`). Nothing was run against a host, gateway, or warehouse.

## 1. The question and the owner's answers

Erik, 2026-12-25:

> "The outside of databricks batten runtime option needs careful design, including ensuring that we are clear about what provides remain usable outside of databricks — unity catalog and ai gateway don't exist, for instance."

His answers, item 656 (2026-12-25):

- Which host first: `"No Databricks at all, the connected one later"`.
- Unity Catalog: `"We should either implement the uc provider in another manner or makr it unavailable. BigQuery or snowflake could be potentially similar."`
- AI Gateway: `"No, if we're exposing a gateway it should be a real one. Again, there are open source ones, and the cloud providers have them. One easy one would be openrouter. Perhaps we need to better encapsulate these provider interfaces and make them pluggable?"`
- Which AI gateway comes first: `"Cloudflare, which limits each person itself"`.
- Which company tables outside of Databricks first: `"BigQuery"`.
- May Batten be built this way: `"Yes, build it in this order"`.
- May Batten keep an encrypted key that renews a person's sign-in: `"Yes, until they sign out or the session ends"`.

This record captures sections 1, 2, 7, and 8 of the accepted design, together with the accepted
order of work (section 9) and open unknowns (section 10). The pluggable provider rules are in
[SD-048](SD-048-pluggable-providers.md). The encrypted session renewal key rule is in
[CONTRACT-017](../contracts/CONTRACT-017-governed-data.md). Sign-in over OpenID Connect is in
SD-039 (proposed).

## 2. Two places outside Databricks

- **Alone.** The host has no Databricks. No workspace, no Unity Catalog, no AI Gateway, no
  Lakebase, no Databricks jobs.
- **Connected.** The host runs elsewhere and reaches a workspace with an identity of its own (a
  service principal). The people who use it do not sign in to Databricks.

Being connected brings back less than it seems. The service principal is the application, not the
person. Whatever Databricks allows or refuses for a single person has no person there to ask about.

**Alone comes first; Connected comes later.**

## 3. What runs where

**Same**: the provider that exists today works. **Other**: another provider does it, and the last
column names the difference. **None**: not available, and an application that needs it does not
start.

| What an application uses | On Databricks | Alone | Connected | What is different or missing |
| --- | --- | --- | --- | --- |
| Its own tables | Lakebase | **Other:** any PostgreSQL 18 | **Same:** Lakebase, or PostgreSQL | Alone the operator runs, backs up and updates the database. Lakebase from outside of the workspace is still to be shown |
| Governed company tables (Unity Catalog) | read with the rights of the signed-in person | **Other**, to be built: BigQuery, reading only. **None** until then, and without BigQuery | **None** for people who sign in elsewhere | The rules for rows and columns stand in the warehouse and count for the single person. SQLite is for tests and is never offered as a replacement |
| Files | Volumes | **None today.** To be built: S3-compatible storage | **Same** with the rights of the application, **none** with those of the person | The provider for a local disk serves one machine only |
| AI models | serving endpoint behind AI Gateway | **Other:** a real gateway, Cloudflare first | **Same** with the rights of the application | Real gateway rules below (section 4) |
| Agents | model called as the signed-in person | **Other**, after a change: today the host insists on the person's Databricks token | as alone | The model is called as the application. Batten records which person asked |
| Sign-in | Databricks Apps | **None today.** To be built: sign-in with the company's own service (OpenID Connect) | as alone | SD-039 (proposed) |
| Groups and finding people | groups of the workspace | groups that the sign-in reports. No search for people who never signed in | as alone | An application that declares the directory does not start |
| Invitations, permission requests, approvals | PostgreSQL | **Same** | **Same** | They need the sign-in. The approval page today knows only Databricks Apps |
| Background jobs | Databricks jobs | **None today.** To be built: jobs in PostgreSQL, run by a worker of the host | **Same**, the work runs in the workspace | The local runner loses its place in a cluster: one machine only |
| Schedules | Databricks jobs | as jobs | **Same** | |
| Messages, live updates, notifications' state | PostgreSQL | **Same** | **Same** | |
| Mail and notifications over HTTPS | SMTP, HTTPS | **Same** | **Same** | A whole delivery is still to be shown, on Databricks too |
| Calls to other services | HTTPS | **Same** | **Same** | Not with a Databricks token of the person |
| Vector search | PostgreSQL with pgvector | **Same**, if the database has pgvector | **Same** | |
| Graph | PostgreSQL | **Same** | **Same** | |
| Secrets | Databricks secret scopes | **Other:** files that the platform mounts | files, as alone | One source per host, named in its approved settings |
| Browser (pages to pictures) | pinned program | **Other:** to be qualified for each system it runs on | as alone | Did not run on serverless either |
| Own programs | not available | **Other:** where the system can isolate them | as alone | |
| Audit | PostgreSQL | **Same** | **Same** | Required, not optional, on a host outside |
| Traces and logs | collector of Databricks Apps, into Unity Catalog | **Other:** any OpenTelemetry collector | as alone | No tables in Unity Catalog |
| Deploying Databricks assets | bundles | **None** | **Same**, as an operator's tool | |
| Ontology | Arras | **Same**, if Arras runs elsewhere | as alone | A gateway that asks for the person's Databricks sign-in does not work |

## 4. Context from the accepted design (identity, models, governed tables)

These summaries orient sections 5 and 6; they state nothing as built and decide no open design
questions.

- **Identity (design section 3; SD-039, proposed).** The host checks OpenID Connect sign-in
  itself. A person is the pair of issuer and subject, never the email address. Unsigned proxy
  headers naming a person are refused. Groups come from sign-in; if none are reported, roles come
  by invitation or by the operator's list. Application table rights stand in PostgreSQL, not Unity
  Catalog. The application never stands in for the person. Exchanging an external sign-in token for
  a Databricks token on a connected host is not part of this design and would be a proof of its own.
- **Models: a real gateway (design section 4).** A host outside calls models only through a real
  gateway; the two direct-key providers stay for tests and are refused on a host outside. Every
  gateway must support Chat Completions or Anthropic Messages with streaming, tool calls and token
  counts; keep model-service keys out of the application; enforce a per-application money limit;
  report usage by application and model; translate refusals so Batten can tell limit reached (and
  until when), content blocked, not allowed, and model service down apart (HTTP status alone is
  insufficient); and store no prompts or answers unless the operator switches that on and names the
  place. Batten sets the application and a made-up name for the person on every call. **Cloudflare
  AI Gateway comes first** (payload logging switched off both in gateway settings and on every
  request; per-person dollar budget enforced by Cloudflare using the host-sent name; content filter
  holds streamed answers back until checked). `agentgateway` (Apache-2.0) follows when a company
  must run the gateway itself. On a host outside, an agent calls the model as the application with
  the person named for limits and records, only when the host's approved settings allow it.
- **Governed tables: BigQuery first, for reading (design section 5; [CONTRACT-017](../contracts/CONTRACT-017-governed-data.md)).**
  A warehouse provider may be added only if the warehouse checks a credential of that one person
  (refusing calls without one), binds values without interpolating SQL text, limits rows and time
  and supports cancellation, and passes the shared tests with two people who have different rights.
  Each query names its dialect and Batten never translates SQL. The operator maps logical source
  names to physical tables. Open-source Unity Catalog is not offered as a replacement (no query
  engine, no row or column rules found). **BigQuery comes first, read-only** (exchanged company
  sign-in token, no Google account per person, no `write` in v1, no `secureContext` shared-account
  impersonation, row rules match the sign-in identity rather than email, silent empty results when no
  row rule names a person, hyphens allowed in the first part of a table name, per-query byte limit
  set by the operator). Snowflake follows when a customer needs it or writing is required. Three
  prerequisites come before BigQuery: encrypted renewal key in PostgreSQL with its encryption key
  outside the database ([CONTRACT-017](../contracts/CONTRACT-017-governed-data.md)), per-provider
  audience-scoped tokens ([SD-048](SD-048-pluggable-providers.md)), and removing the Databricks
  warehouse choice from the common governed-data port.

## 5. What an application is told

1. **Before installing.** One command compares what an application declares with what a host offers.
   It needs no start and no database. It lists every declared need as `same`, `other` (with the
   difference) or `none` (with the reason), and names it as the application does, for example the
   model `summary` or the file store `reports`.
2. **At the start.** The host refuses to start if something needed is missing, and names everything
   that is missing at once. Today it stops at the first one, often without its name.
3. **While running.** A need that was met at the start can fail later, for example because the
   model service is down. That is another error than "this host does not have it".
4. **Optional needs.** An application can mark a need as optional. Then it starts without it and can
   ask the host whether it is there, to hide a page or a button. A call all the same gets
   `capability_unavailable` with the name. Batten has no such mark today: everything declared is
   needed.

The reasons are a closed set:

- `needs_databricks`
- `needs_person_in_databricks`
- `no_provider_configured`
- `not_built`
- `system_not_supported`

There is no silent replacement. A provider that works on one machine only, or only for tests, is
never chosen for a host outside; it is refused by name.

## 6. One host

- One host program, not a second one. Databricks Apps is one platform for it, a container another.
  The operator's approved settings name one provider for each need ([SD-048](SD-048-pluggable-providers.md)).
- The container host (alone) has no Databricks library in it. A connected host is the same host
  with the Databricks providers added, as a second pinned package list.
- The pinned package list, the approved settings and the check that the host cannot change its own
  program stay as on Databricks ([ADR-023](../adr/ADR-023-host-module-locks.md),
  [ADR-024](../adr/ADR-024-the-apps-host-admits-one-application-wheel.md),
  [ADR-025](../adr/ADR-025-operator-commands-run-in-a-locked-operator-profile.md)).
- [SD-038](SD-038-a-host-on-a-container-platform.md) (proposed) describes the connected host. Its
  identity seam, secret files, readiness check and image serve both. It remains a proposal, becomes
  the last step (step 5), and takes over what this record says when brought in line with it.

## 7. Accepted order of work

Each step ends with an application that runs, in a container with PostgreSQL and without any
Databricks.

1. **The frame, tables and people.** Providers named in the settings, sign-in, secret files, own
   PostgreSQL, audit, the check before installing, all missing needs at once. Shown with Batten Todo
   or Shared Notes, two people with different rights and two copies of the host.
2. **Models and agents, messages, mail.** Cloudflare with its limit for each person, agents that
   call as the application. Shown with a part of Quoin.
3. **Company tables from BigQuery,** for reading, with the rights of the person. Shown with two
   people who may see different rows and columns, and with a session that lasts longer than an
   hour.
4. **Files and jobs.** S3-compatible storage, jobs and schedules in PostgreSQL. Shown with Quoin's
   scheduled work.
5. **Connected to a workspace.** SD-038 to SD-040 (all proposed), brought in line with this design.

When a customer needs it: a gateway the company runs itself (`agentgateway`), Snowflake, writing to
company tables. UX Builder Studio can move after step 3 if it only reads governed tables; that is to
be checked.

Trying steps 2 and 3 for real needs an account at Cloudflare and a project in Google Cloud with a
test sign-in service. The code and its tests do not wait for them; a release does.

## 8. Not known and open design questions

From section 10 of the accepted design (not known):

- Whether agents can stream through Cloudflare with Batten's agent library, and what its refusals
  look like.
- Whether Google's rules for columns work for people who come in with a company's sign-in.
- Whether Snowflake's interface for queries takes the token of a company's sign-in.
- Whether Lakebase can be reached from outside of the workspace, from start to end (only for
  step 5).
- Which platforms beside Linux on x86-64 are wanted.
- The study of other platforms that SD-038 mentions was not found. If it exists, it has to be read
  before step 1.

Design questions left open (not decided by this record):

- The exact command name, input arguments and output format for the offline pre-install check.
- The schema and API spelling for marking a declared capability requirement as optional (see
  [CONTRACT-003](../contracts/CONTRACT-003-composition.md)).
- The container lock profile name, digest and whether Linux aarch64 is required for step 1.
- How Cloudflare's rules are checked at start if Cloudflare's API does not allow reading them with
  the host's key, and the exact refusal bodies for Cloudflare's policies (to be tried live).
- How the approval page runs on a host outside Databricks Apps (today it knows only Databricks Apps
  sign-in).
- How the browser capability and own programs relate to SD-037's ban on Chromium and extra
  interpreters on hosts.
- Whether UX Builder Studio only reads governed tables (to be checked before step 3).
- Whether exchanging an external sign-in token for a Databricks token on a connected host is ever
  attempted as a separate proof.
