---
ddx:
  id: SD-013
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-012
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-037
      kind: informed_by
    - id: CONTRACT-039
      kind: informed_by
    - id: SD-007
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: SD-034
      kind: informed_by
    - id: SD-035
      kind: informed_by
---

# SD-013: One host serving many draft apps

**Status**: Proposed. Nothing in it is built. Section 8 lists what the maintainers decide; until then
every choice here is a recommendation.

## 1. Why

`batten run FILE` serves one bundle from one store. A bundled app with a prepared worker has its own
process, port and PostgreSQL cluster. The registry page can list several apps, but its list is fixed
when the host starts (`registry_app` takes a tuple).

The first consumer is UX Builder Studio. While somebody builds an app, the studio runs a **draft** of it
on sample data. The draft changes every time the builder saves. Twenty apps in progress need twenty
processes, ports and clusters, and each save is a restart. The studio wants one host that holds the
drafts, and that adds, replaces and removes one while the others keep serving.

**Published apps are not part of this design.** A published app holds real data, and local identities
are loopback development identities (CONTRACT-012). The recommendation is that each published app is
its own Databricks App, deployed and approved the ordinary way.

## 2. What does not change

- A draft passes the same checks as a bundle does today (CONTRACT-015), and has a store, admitted
  digest, hooks (SD-007), storage directories and audit attribution of its own.
- Start never migrates.
- Every operation is denied unless the release grants it (CONTRACT-035 rule 7).
- `batten run` and every deployed host are untouched. Admission on them stays the operator's alone.

## 3. Design

### 3.1 The host

```text
batten serve --drafts DIR --port 8830 --admin SOCKET [--admitter ID=SOCKET]
```

`DIR` is the host's own directory. It holds one store per draft and the host's admission ledger. The
host serves only stores it made itself in `DIR`; it never opens or adopts another.

Each draft is mounted at `/apps/<slug>/` with what a bundled app serves today: its page, its operations
and its session routes. A bundled app does not serve `api/transfers`, so a draft does not either. The
registry page lists the drafts admitted now.

**Who may open a draft.** The people are the release's fixture actors, each with its roles, as in any
prepared bundle today. There is no roster of its own. A session belongs to one draft, because two
releases may give one actor id different roles.

**One origin.** All drafts share the host's origin, and a cookie's path does not separate pages of one
origin. A draft's page can therefore act on another draft as the signed-in fixture actor. That is
acceptable for sample data on loopback, and it is one more reason not to serve live data this way.

**Presence and MCP.** No bundled host reads `person_only` or mounts the passkey routes (CONTRACT-037),
and the local host serves MCP over stdio only (CONTRACT-039). This design adds neither. A passkey's
relying party is the origin's host, so passkeys would be shared by all drafts. Whoever wires them here
must settle that first.

### 3.2 Who may admit a draft

Two callers, on two local sockets. Each socket has mode `0600`, and neither is on the app port, so a
browser cannot reach them.

| Call | What it does | Operator | Draft admitter |
| --- | --- | --- | --- |
| `admit(slug, bundle, prepared_sha256, install, install_sha256)` | Makes a store, admits the bundle and mounts it | yes | yes |
| `readmit(slug, ...)` | Admits a new build on the draft's store, under `--readmit`'s rules | yes | yes |
| `replace(slug, ...)` | Admits a new build on a new store with its sample rows, and sets the old store aside | yes | yes |
| `stop(slug)`, `start(slug)` | Unmounts or mounts it | yes | yes |
| `remove(slug)` | Unmounts it and forgets its admission. The store is set aside, not deleted | yes | yes |
| `list()` | Slug, state and admitted digests | yes | its own drafts |
| bind a profile (secrets, connections) to a slug | As `--profile` does today | yes | never |

**The draft admitter** is a new, narrow identity, `draft-admitter:<id>`. The operator names it when the
host starts, and without `--admitter` there is none. For the studio it is the studio's server.

This changes the trust model, so it is stated plainly. Today a person reviews a bundle and hands the
host its digest. Here the program that built the bundle supplies the digest, so **the digest shows that
the bytes arrived intact, and nobody has reviewed them**. What makes that acceptable is what a draft
cannot reach:

- **Only drafts.** The identity exists only on a host started with `--drafts`. No deployed host and no
  `batten run` accepts it. It can never admit code to live data, or give anybody access to it.
- **Only its own.** It cannot name a draft the operator or another admitter made.
- **No way out.** A draft it admits may declare storage, `directory`, audit slots and entitlements. One
  that declares `secrets` or `connections` is refused, unless the operator has bound a profile to that
  slug.
- **Sandboxed code only.** The worker and hooks run under Node's permission model, which denies them the
  network. `--drafts` therefore refuses `--allow-ungated-network`.
- **Checked SQL only.** `--init` today runs the install plan's statements as the cluster's
  administrator, which is safe only because an operator approved them. Here every statement must be one
  of the forms re-admission already accepts, and it runs as the draft's own owner role.

It is **not** the companion of SD-023 (proposed in
[#168](https://github.com/DocumentDrivenDX/batten/pull/168)). A companion calls operations of an
app that is already admitted, and admits nothing. The admitter admits drafts, and calls none of their
operations. One program may hold both, each with its own credential.

Every call on either socket writes a required audit row with the identity, slug, call, digests and
outcome. If the row cannot be written, nothing is done (`audit_unavailable`).

### 3.3 Replacing a draft while others serve

`readmit` stops new calls to that draft (`unavailable`), lets the calls in flight finish, and applies
the build. The new build is served once its pin has committed. If it is refused, the old build serves
again. No other draft notices either outcome.

A build whose tables changed beyond what re-admission takes is refused. The admitter then calls
`replace`, which is right for sample data and needs no migration (SD-014).

### 3.4 One cluster, one role prefix per draft

Each draft gets a database in one shared cluster. Roles belong to the cluster, and every prepared bundle
uses the same three today (`batten_guard_owner`, `batten_guard_runner`, `batten_guard_batch`). So the
host gives each draft a short id, and its roles carry that id. No role is a member of another draft's,
and `CONNECT` on a database is granted to its own roles only. `batten run` keeps the fixed names.

This comes first, not last. Both the shared cluster and a Databricks form need it, and a cluster per
draft would be built and then thrown away.

### 3.5 Limits

Each draft keeps the bundled host's cap of four calls at once, and the host has a total cap. The operator
sets the most drafts and the most disk an admitter may use, and past them `admit` is refused. A worker or
hook that crashes fails only its own call.

## 4. Drafts on Databricks

A deployed studio needs its drafts on Databricks, so this is the first question in section 8. The
recommended form is one App for drafts, separate from every published app, with a schema per draft in one
Lakebase database and the prefixed roles of 3.4. The people would be those the workspace signs in, let in by an
admitting group (SD-022), an invitation (SD-034) or a shared installation (SD-035). No new way to say who
may use a draft is needed.

That form needs a design of its own. It must say how the admitter reaches the host there, how the fixed
schema names (`app_data`, `batten_guard`) become one set per draft, and how hooks run, since the
Databricks host refuses them until SD-007 slice 3.

## 5. Alternatives considered

- **One `batten run` per draft.** Works today, at the cost in section 1.
- **One app with every draft's tables in it.** One bad build would stop the others, and their access
  rules would mix.
- **Live apps on this host too.** Its identities are development stand-ins, and the program that built a
  release would admit it to real data.
- **Only the operator admits.** The studio saves many times an hour, so in practice it would hold the
  operator's own credential, which is wider than the admitter.
- **A `grants` call with a roster per app.** It would be another way to say who may use an app, beside
  SD-022, SD-034 and SD-035.

## 6. Slices

1. `batten serve --drafts` with the operator's socket, prefixed roles in one cluster, and every call of
   3.2 except `replace`. Tests: two drafts serve at once; one is re-admitted while the other serves; a refused
   admission leaves both as they were; one draft's roles cannot connect to another's database.
2. The draft admitter and `replace`. Tests, each a refusal: another's draft; declared connections with no
   profile; an install statement outside the accepted forms; an ungated Node; no audit row.

Jobs, schedules and notifications in a draft, unloading idle drafts, and several releases of one app
side by side are separate features. Each needs its own design.

## 7. Depends on

Re-admission and overlapping calls on the bundled host (CONTRACT-015), both built. Nothing here waits for
SD-014.

When it is built, CONTRACT-015 changes: it says that the operator authorizes the exact prepared contract.

## 8. Questions for the maintainers, with a recommendation for each

1. **Where do drafts run: Databricks, the local host, or both?** Recommended: both, in this order. Build
   slices 1 and 2 locally, where the studio is developed and the role prefix can be proven, then design
   the Databricks form (section 4). If only the Databricks form is wanted, skip `batten serve` and keep
   3.2 and 3.4 as input to that design.
2. **Is a published app one Databricks App, or do many share one?** Recommended: one App each, through the
   ordinary deploy, so each has its own identity, approval and failure. Sharing is cheaper and can be
   taken up if the number of Apps becomes a problem. The studio team has not decided this either.
3. **May an application's server admit code at all?** Recommended: only drafts, as the draft admitter of
   3.2, and never on live data.
4. **Should the operator's surface also be HTTP with a token,** for operators who cannot use a Unix
   socket? Recommended: no, until somebody needs it.
