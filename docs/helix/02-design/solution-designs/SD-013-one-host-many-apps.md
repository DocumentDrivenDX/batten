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
    - id: CONTRACT-012
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: SD-007
      kind: informed_by
---

# SD-013: One local host serving many bundled apps

**Status**: Proposed. Nothing in it is built.

## 1. Why

`batten run FILE` serves one bundle from one store. The registry page can list several apps,
but its list is fixed when the host starts (`registry_app` takes a tuple), and each bundled
app gets the same fixed role names (`batten_bundle_owner`, `batten_bundle_person`,
`batten_bundle_batch`).

The first consumer is UX Builder Studio. It builds apps and runs each one twice:

- **the draft**, on sample data, which changes every time a builder saves;
- **the live app**, on real data, which changes when a builder publishes a release.

A studio with twenty apps would need forty `batten run` processes today. Each would have its
own port and its own PostgreSQL cluster. Each change would also mean a restart. The studio
wants one Batten host that holds all of them. It adds, replaces and removes one app while
the others keep serving.

## 2. What does not change

- Each app is admitted exactly as a bundle is today (CONTRACT-015). The operator gives the
  reviewed manifest digest and the approved install plan. Nothing runs because a bundle
  says so.
- Each app keeps its own store, its own admitted digests, its own hooks (SD-007), its own
  storage directories and its own audit attribution.
- Startup never migrates. Re-admission keeps the rules CONTRACT-015 gives it, widened only by
  SD-014.
- An app's page and operations keep the routes they have. They move under the app's slug.
- Local identities stay loopback development identities (CONTRACT-012).

## 3. Design

### 3.1 A host of many apps

A new mode of the local host serves a set of apps that can change while it runs:

```text
batten serve --apps DIR --port 8830 --admin SOCKET
```

`DIR` is the host's own directory. It holds one store per app and the host's admission
ledger. Each admitted app is mounted at `/apps/<slug>/`, with the routes a bundled app has
today: its page, `api/operations/{operation}` and `api/transfers`. The sign-in routes
(`/api/session`, `/api/local-session`, `/api/logout`) are the host's, once. A person signs
in once and is the same subject in every app.

The registry page lists the apps that are admitted now, not a list fixed at start.

### 3.2 The operator's surface

Adding and changing apps is an operator action, not an app operation. The host listens for
it on a separate local socket (`--admin`), never on the app port. The socket is owned by the
operator's OS user, with mode `0600`. A browser cannot reach it.

| Call | What it does |
| --- | --- |
| `admit(slug, bundle, prepared_sha256, install, install_sha256)` | Makes the app's store and admits the bundle, as `batten run --init` does. Then mounts the app |
| `readmit(slug, bundle, prepared_sha256, install, install_sha256)` | Admits a new build on the app's store, as `--readmit` does. Calls in flight finish first, and new calls wait. The new build is served only once its pin has committed |
| `stop(slug)` / `start(slug)` | Unmounts or mounts the app. Its store stays |
| `remove(slug)` | Unmounts the app and forgets its admission. Its data stays (destroying it is SD-015) |
| `grants(slug, roster)` | Replaces who may use the app, and in which roles, in one step (§3.4) |
| `list()` | Each app's slug, state, admitted digests and store revision |

The same calls are offered as a command (`batten apps admit …`), which talks to the socket.
Each call is audited as the operator, with the slug, the call and its outcome.

A refused admission or re-admission changes nothing for that app, and nothing for any other.

### 3.3 One store per app

Each app gets its own PostgreSQL database. Its role names are prefixed with a short id that
the host gives the app at admission, so two apps never share a role. The fixed names
`batten_bundle_*` stay for `batten run`.

Slice 1 runs one cluster per app, so the role rule holds without a change to provisioning.
Then one cluster with prefixed roles follows, which is much lighter. That is open question 1.

An app's storage resources live under its own store directory, as today. Its secrets and
connections come from the operator's profile layers for that app (`--profile` per app at
`admit`).

### 3.4 Who may use each app

A bundled app today has one fixed local subject. A host of many apps needs a roster per app:
which subjects may use it, and in which of its roles. The operator supplies it with `grants`.
The host replaces it atomically, and the next call sees it. The rules are those of
CONTRACT-035: everything not granted is denied.

For the studio, the roster comes from its own sharing records. The studio's server, acting
as the operator, sends it again when sharing changes.

### 3.5 Limits and failures

- Each app keeps the bundled host's cap of four calls at once. The host also has a total cap.
- An app with no calls for a while can be unloaded, meaning its worker processes and, in
  slice 1, its cluster. It loads again on the next call. That call waits, up to a limit.
- A worker or hook that crashes fails only its own call. One app's refused re-admission
  never stops the others.
- Audit frames carry the app's slug.

### 3.6 What each app may declare

A bundled app may declare only storage, secrets and connections today (CONTRACT-015).
Studio apps also declare schedules and notification channels. The host of many apps admits,
for each app, what the plain local host already admits: jobs, schedules and notify. They are
bound from that app's profile layers. The local supervisor ticks the schedules of every
mounted app.

## 4. Alternatives considered

- **One `batten run` per app.** This works today. But it costs one process, one port and one
  cluster per app, and a restart per change.
- **One app with every studio app's tables in it.** The apps would share one admission and
  one worker. One app's bad build would stop the others, and their access rules would mix.
- **Admission as an app operation.** That would let a release or a browser choose code. The
  operator's surface stays separate, as it is for `--init`.

## 5. Slices

1. `batten serve --apps` on the local host, with the admin socket, `admit`, `readmit`,
   `stop`, `start`, `remove` and `list`. One cluster per app, and the shared sign-in. Tests:
   two apps served at once; one re-admitted while the other serves; a refused admission
   leaves both unchanged.
2. `grants` per app (§3.4), and audit by slug.
3. Jobs, schedules and notify in each app (§3.6).
4. Unloading idle apps, and one cluster with prefixed roles.
5. Several releases of one app on one store, chosen per person (release channels). This needs
   SD-014's rule that a migration keeps older releases valid.
6. The Databricks host. This is an open question.

## 6. Depends on

- Re-admission on a lasting store, and overlapping calls on the bundled host (CONTRACT-015),
  both built.
- SD-014 for a re-admission that changes tables. Without it, `readmit` keeps today's limits.
- SD-015 for removing an app's data.

## 7. Open questions

1. Is one cluster per app good enough for slice 1? Or should prefixed roles in one cluster
   come first?
2. Should the admin surface also be HTTP on a second loopback port, with an operator token,
   for operators who can't use a Unix socket?
3. On Databricks, is the answer one App per studio app, or one App serving many apps from one
   Lakebase database with a schema per app? The latter needs the same role prefixing.
4. Should the shared sign-in also carry each person's groups, so an app's roles can be given
   by group (as `groupRoles` does on Databricks)?
