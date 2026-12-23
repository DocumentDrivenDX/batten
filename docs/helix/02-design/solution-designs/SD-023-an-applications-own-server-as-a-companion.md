---
ddx:
  id: SD-023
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
    - id: CONTRACT-040
      kind: informed_by
    - id: SD-012
      kind: informed_by
---

# SD-023: An application's own server calling its host as a companion

**Status**: Slices 1 and 2 are built for the local host and the standalone Databricks host, and
tested on one machine. Slice 3, the workspace run, is not done. The embedded host is unchanged: an
application in the same process calls in directly. Section 8 lists where the build differs from
this design.

## 1. Why

Some applications have a server of their own beside their Batten host. That server must read and
sometimes change the application's records as itself, not as a person.

The first consumer is UX Builder Studio. Its Node server reads the studio's records (who runs the
organisation, the teams, who may use each app) for the checks its routes still make. It writes
only the registrations of the apps it makes and removes. It acts as identity `studio-server`. On
the local host it signs in through `/api/local-session`, which serves loopback development
identities only. The studio's deployed copy on Databricks Apps is moving its records onto a
Batten host in the same App, and there it has no way in:

- The Databricks host admits a person from the Apps proxy's forwarded headers, checked against
  the roster and, in `token` mode, against the person's own token.
- A service principal is admitted only as a job's batch actor (`JobIdentity`), and never over
  HTTP.
- Sending forged forwarded headers from loopback would break the trust model the host is built
  on. The host must never accept them as a way in.

The embedded host (#97) lets a Python application keep its own routes in the same process.
That doesn't help a server written in another language, or one that runs as its own process.

## 2. What does not change

- People still come in only through the Apps proxy, or local sessions on the local host. The
  public port never admits a companion.
- A batch actor is still only for jobs. A companion is not a batch actor, and a job is not a
  companion.
- Every call still passes the operation's declared authorization (deny by default, #94),
  entitlements (CONTRACT-035) and the permission ledger.
- `/api/local-session` stays a development route.

## 3. Design

### 3.1 Declaring a companion

The release declares each companion and the operations it may call, in `capabilities.json`:

```json
"companions": [
  {"id": "studio-server", "operations": ["snapshot", "register_app", "remove_app"]}
]
```

The operator binds it in the approved environment. The binding names the principal
`companion:studio-server` and gives it declared roles through the usual `roles` assignments:

```json
"companions": [{"id": "studio-server", "socket": "/tmp/batten/companion.sock"}]
```

A call is allowed only when both of these hold:

- the release lists the operation for that companion;
- the companion's roles pass the operation's declared authorization.

The Databricks host already admits a `capabilities.json` that holds only `audit`,
`entitlements` and `resources` (CONTRACT-015). `companions` joins that list.

The release says what the companion is for, and the operator decides whether it gets it. A
binding the release doesn't declare refuses start. A declared companion the operator doesn't
bind is simply not served, and `--check` lists it.

### 3.2 How it authenticates

The companion gets a private way in, not a header on the public one:

- **Its own listener.** The host serves companions on a Unix domain socket at the bound path, in
  a `0700` directory, owned by the host's user. The Apps proxy reaches only the public port, so
  no request from outside the container can arrive here. Where a socket isn't available, a
  loopback port is the fallback, and only with a token.
- **A token from the host.** At each start, the host makes a 256-bit random token for each
  companion. It writes it to `<socket directory>/<id>.token`, mode `0600`. The companion reads
  it at start, and again on a `401`. A restart rotates it. The host compares it in constant time
  and keeps only its hash.
- **No forwarded identity.** A request on the socket with any `x-forwarded-*` header is refused
  (`invalid`). The host never reads a person from it.

The actor is `Actor("companion:<id>", session=<start id>, kind="service")`. It has no person's
token, so governed data, files under the `person` authority, `caller` model aliases and
`auth.person` egress all refuse it, as they refuse any service actor.

The trust boundary is the container and its user, as it already is for the App's own service
principal credentials. Code that can read the token file is the companion. That includes a
pinned executable on Linux, which can read the host user's files (CONTRACT-040, residual risk). No
host builds an executables binding yet. One that does must keep the socket's directory out of the
program's reach before it serves a companion.

### 3.3 What it may call

The socket serves only `POST /api/operations/<op>`, with the same body, keys, `issued_at`,
receipts and limits as the public route. There's no realtime, no file transfer, no agents, and no
session route.

The hosted worker sees the companion like this:

```json
{"id": "companion:studio-server", "key": "studio-server", "email": "",
 "name": "studio-server", "roles": ["records-reader", "registrar"]}
```

An operation that requires a resource entitlement treats the companion like any subject: it
needs its own entitlement row. Receipts record the companion's subject.

### 3.4 Hosts

| Host | Listener | Notes |
| --- | --- | --- |
| Local (`batten run`) | a socket under the app's store | Replaces `/api/local-session` for the studio's server. The development route stays for people |
| Databricks, standalone | the bound socket path in the App's container | One App runs both processes. The deploy guide shows a launcher that starts both and stops both |
| Databricks, embedded | the same, from `embedded.py` | An embedding Python application calls in-process and needs no companion |

With replicas, each container has its own host, socket and token.

### 3.5 Refusals and audit

| Condition | Answer |
| --- | --- |
| No token, or the wrong one | `401 unauthenticated`, socket only |
| A forwarded header on the socket | `400 invalid` |
| An operation the release doesn't list for this companion, or roles that don't pass | `403 denied` |
| An operation that needs a person's token | `permission_denied` |

Each call is audited like a person's, with subject `companion:<id>`, kind `service`, the start
id, the operation and the outcome. A refusal on the socket is audited with a reason class
(`no_token`, `bad_token`, `forwarded_header`, `not_listed`). Refusals are counted and
rate-limited, as `IngressDenials` does for the public route. The token never appears.

## 4. What it doesn't do

- A companion in another App or on another machine. That would need the App's service principal
  token, or workload identity, checked by the host (section 5).
- A companion acting for a person. When the studio's server must act as a person, the person's
  own request should reach the host through the proxy.
- Any use of the companion by a job, or of the batch actor by the companion.

## 5. Alternatives considered

- **The App's own service principal token**, minted from the App's credentials and checked by the
  host against the workspace. It works across containers, but the same principal is the host
  itself and the job batch actor, so the host can't tell them apart. It also costs a workspace
  call. It could be a second way to authenticate later, for a companion outside the container.
- **Trusting loopback with forwarded headers.** This defeats the token check. Any process that
  can reach loopback could claim to be any person.
- **A shared secret the operator sets.** It needs rotation by hand, and it would sit in the
  environment of every process. A token per start needs neither.
- **The embedded host.** It works only for a Python application in the same process.

## 6. Slices

1. The declaration, binding, socket, token and audit, on the local host. Tests: no token, a wrong
   token and a forwarded header are refused; an unlisted operation is refused even when the
   roles would pass; a listed one runs with the companion's identity; the token is in no log or
   audit record; a restart rotates it.
2. The Databricks hosts (standalone and embedded), and the deploy guide's launcher for two
   processes.
3. A workspace run: a companion process in an App reads and writes through the socket, and a
   request from outside the App can't reach it.

## 7. Questions for the owner, with a recommendation for each

1. **Should the operator be able to rotate a companion's token without a restart?** Recommended:
   no. A restart already rotates it, the token never leaves the container, and code that could
   read the old one can read the new one.
2. **Should a companion be able to read the receipts of its own earlier writes, for recovery
   after a crash?** Recommended: not in these slices. A retry with the same key already returns
   the receipt. A companion that has lost its keys needs its own design.
3. **Is one declared list of operations enough, or should a companion also be limited to reads
   unless the operator allows writes?** Recommended: the list is enough. The operator decides
   writes already, through the roles it assigns.

## 8. As built

- **Local host.** `batten run BUNDLE --companion ID=SOCKET` binds a companion. Its identity is the
  release's fixture actor `companion:<id>`, with that actor's roles, because the local worker
  knows callers only as fixtures. Its subject is the same on both hosts, so records rules,
  receipts and audit rows match. A companion with no such fixture refuses start.
- **Databricks host, standalone.** The environment's `companions` binds each companion, and its
  roles come from the `roles` assignments that name `companion:<id>`. A bound companion with no
  role refuses start. `prepare_databricks_app.py` copies `companions` from the identities file
  into the environment. The socket answers `503 unavailable` until the host has started.
- **The embedded host** is not changed, and there is no launcher for two processes in the deploy
  guide yet.
- **The socket** answers `404 not_found` for any other path or method. A socket path must be
  absolute and at most 100 bytes. A path that exists and isn't a socket refuses start; a stale
  socket is replaced.
- **The companion's email is empty**, so a records rule keyed on the user's email never matches
  it. Name it by subject or role.
- **No `--check` listing.** A declared companion the operator doesn't bind is not served, and
  nothing lists it yet.
