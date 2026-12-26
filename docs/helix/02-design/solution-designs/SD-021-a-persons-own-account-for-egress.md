---
ddx:
  id: SD-021
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-029
      kind: informed_by
    - id: CONTRACT-028
      kind: informed_by
    - id: CONTRACT-017
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-037
      kind: informed_by
---

# SD-021: A person's own account at another service, for egress

**Status**: Proposed. Nothing in it is built. It lands after SD-017 (proposed), which gives it a
writable secret source and the rule for a present person. It adds to `batten.network.egress/1`;
the service inventory lists it as a gap of `network-egress`.

## 1. Why

Network egress (CONTRACT-029) signs a request in one of two ways:

- **`auth.secret`**: the application's own credential, one per application (CONTRACT-028);
- **`auth.person`**: the signed-in person's platform token, traded for another audience by an
  exchange the operator writes (CONTRACT-017). Only the Databricks host has a source for it.

Neither covers the common case: each person signs in to another service with their own account,
once, and the application then calls that service as them. That is OAuth 2's authorization
code flow. Batten has no sign-in route for it, no place to keep each person's refresh token, and
no refresh.

The first consumer is UX Builder Studio. An app it builds may declare a connection that signs in
as each person: a time tracker reads each person's Google Calendar; a review board lists each
person's GitHub pull requests. The studio's deployed copy on Databricks Apps is moving its records
onto a Batten host in the same App, and this is one of the pieces still done outside Batten.

The studio's own server does it today as a stopgap. It shows what the host must do:

- send the person to the service's sign-in page with PKCE (S256), and bind the `state` to that
  person, for ten minutes, once;
- on the way back, check it is the same person, trade the code for tokens, and return only to a
  path on the same site;
- keep tokens per app, connection and person, in the host's secret store;
- refresh an expired token, and forget one the service no longer accepts;
- refuse a call with "connect your account first" when the person has not connected;
- never let a scheduled job use a person's account.

## 2. What does not change

- Every CONTRACT-029 rule still applies: approved hosts, no redirects, the public-address rule,
  one deadline, a bounded reply, and no `Authorization` or `Cookie` header from the application.
- `auth.secret` and `auth.person` are unchanged. This adds a third kind.
- The application never sees a token, a code or a verifier.
- A batch actor never has a person's credential (CONTRACT-017).

## 3. Design

### 3.1 Declaring an account

An application declares each account under `batten.network.egress/1` settings, beside
`connections`:

```json
"accounts": [{
  "id": "google-calendar",
  "title": "Google Calendar",
  "roles": ["member"],
  "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
  "token_url": "https://oauth2.googleapis.com/token",
  "revoke_url": "https://oauth2.googleapis.com/revoke",
  "client_id": {"secret": {"purpose": "google-client-id"}},
  "client_secret": {"secret": {"purpose": "google-client-secret"}},
  "client_auth": "post",
  "scopes": ["https://www.googleapis.com/auth/calendar.readonly"],
  "params": {"access_type": "offline", "prompt": "consent"}
}]
```

- `roles` names the app's roles whose people may connect an account.
- `client_id` is a literal or a secret reference. `client_secret` is a secret reference, or
  absent for a public client. `client_auth` says how it is sent to the token host: `post` (the
  default, in the form body) or `basic`.
- Every URL is `https`, with an exact host and no credentials. `revoke_url` is optional.
- `params` are extra sign-in parameters, as strings. They may not set `response_type`,
  `client_id`, `redirect_uri`, `scope`, `state` or `code_challenge*`.

A connection then names the account: `"auth": {"account": {"id": "google-calendar"}}`. The token
host may differ from the API host (Google's does). Each is approved on its own.

### 3.2 Operator approval

| Request | Approves | Risk |
| --- | --- | --- |
| `accounts/connect/<account>` | the account as declared: sign-in host, token host and scopes | credential |
| `egress/account/<account>@<host>` | sending that account's tokens to one API host | credential |
| `secrets/send/<purpose>@<token host>` | the client secret, to the token host only (existing) | credential |

A release that asks for scopes beyond the grant is refused at admission
(`capability_unavailable`). The local host without a ledger takes the same pairs from
`Caps.account_hosts`, as it does `person_hosts`. The first request's params show whether connecting
needs a present person (section 3.3).

### 3.3 Host routes

Beside the session routes, under the app's base path. All are for an undelegated, signed-in
person only.

| Route | Answer |
| --- | --- |
| `GET api/accounts` | each declared account: id, title, `connected`, when, and the scopes the service granted |
| `POST api/accounts/<id>/connect` `{return_to, presence?}` | `{address}`: the service's sign-in page |
| `GET api/accounts/callback?code&state` | trades the code, then `303` to `return_to` with `account=<id>&outcome=connected\|refused\|failed` |
| `DELETE api/accounts/<id>` | disconnects: revokes at the service when it can, then forgets |

- **The gate.** The host reserves the operation id `batten.accounts.connect/<account>`, granted to
  the account's `roles`, and asks `Identity.check` for it, as SD-017 does for its own reserved ids. Disconnecting asks the same.
- **A present person.** `state` is bound to the subject, but an agent holding the person's token
  *is* that subject. It could start `connect`, sign in to the service with an account of its own,
  and the person's later calls would read and write the agent's account. So `connect` follows
  SD-017's rule. Where the host has a presence verifier, it needs a passkey assertion
  (CONTRACT-037) for the reserved id, with `{"account": "<id>"}` as its inputs. Where there is
  none, the operator must accept the risk by name in the account's binding
  (`"connect": "bearer-accepted"`), or admission refuses the account. `DELETE` needs no assertion:
  the worst it does is make the person connect again.
- **The same session.** The pending record also keeps a hash of the session reference, and the
  callback must come from it. On the Databricks host that reference is the person's user id, not
  a browser session, so there it adds nothing, and presence is the only barrier.
- **Starting.** `POST` needs the exact `Origin` and JSON. The host makes a 32-byte `state` and a
  32-byte PKCE verifier. It keeps a pending record by the state's hash: app, account, permanent id,
  session hash, verifier, `return_to`, and ten minutes. A record is used once.
- **Coming back.** The callback is a `GET`, and it changes nothing without a valid, unexpired and
  unspent `state`. It passes the same gate as any page. The signed-in person must be the pending
  one; if not, the record is spent and nothing is kept. An `error` from the service ends as
  `refused`. The code goes to `token_url` through the egress transport, with the same address rule,
  no redirects, the connection deadline and a 64 KiB reply cap.
- **Where back is.** `return_to` must be a path under the app's base. Anything else becomes the
  base. The `redirect_uri` is built from the one origin the operator configures for the host,
  never from the request's `Host`. One callback serves every account of an app, so the operator
  registers one address.

### 3.4 Where tokens live

Each connected account is a **link**: a row in the app's stores, and its tokens.

- **The row.** `{link, application, account, permanent_id, subject, connected_at, last_used}`, with
  no token. `link` is 32 random hex characters. `permanent_id` is the person's id in CONTRACT-001
  (`workspace-user:<id>`, `invited:<32 hex>` or `local:<32 hex>`), so a new person who is given an
  old address never finds the old person's link. A person with no permanent id can't connect
  (`no_permanent_id`). `subject` is their sign-in subject, kept only to ask admission (section 3.7).
- **The tokens.** `{access_token, refresh_token, expires_at, scope}` as JSON, kept under `link`. A
  list of keys therefore says nothing about who connected, and no host key is needed to hide it.
- **Order.** The row is written first, as `connecting`, and marked `connected` once the tokens are
  kept. A crash in between leaves a row the sweep removes, never a token nobody can find.

| Host | Tokens | Rows and pending sign-ins |
| --- | --- | --- |
| Local | SD-017's file source, in a directory of its own under the app's store, `0600` | the app's store |
| Databricks | encrypted rows in the PostgreSQL stores schema (recommended, question 2) | the stores schema, so any instance can take the callback |

**Encrypted rows.** Tokens are encrypted with AES-256-GCM, with `application`, `account` and `link`
as associated data, so a value copied to another row doesn't open.

- **Source of the key.** The operator makes a random 32-byte key and binds it from their secret
  source, as `accounts.key`. The host can read it and not write it. No application purpose may name
  it, so `batten.secrets.resolve` can't return it.
- **Rotation.** Each row names the key it was written with. The operator binds the new key as
  current and the old one as previous. A row is rewritten at its next refresh, and an operator
  command rewrites the rest. The old key is then unbound.
- **Loss.** The tokens can't be read. Those links answer `account_not_connected`, and each person
  connects again. Nothing else depends on the key. Refresh tokens that can no longer be read can't
  be revoked by the host, so the operator revokes the client at the service if that matters.

### 3.5 Sending as the person

For a connection with `auth.account`:

1. The actor must be a signed-in person. A batch or service actor is `permission_denied`
   before anything is read.
2. No link, or a link the service will no longer refresh: `account_not_connected`. The page
   can show "Connect your Google Calendar account".
3. A token that expires within 60 seconds is refreshed at `token_url` first. On Databricks a
   PostgreSQL advisory lock per link keeps two instances from spending one rotating refresh token
   twice. If the new tokens can't be kept, the call fails and the link is marked unusable. The
   refresh counts against the connection's `timeout_ms`.
4. The token goes as `Authorization: Bearer`, to an approved API host only. The token host only
   ever receives client credentials, codes and refresh tokens.

### 3.6 Audit

Recorded: `accounts:connect|disconnect|refresh|remove:<account>`, the actor, the app and the
outcome. A removal carries its reason (`revoked`, `offboarded`, `undeclared`). Egress calls are
captured as today, with the account id.

With presence, a connect also carries the passkey facts of CONTRACT-037. The row for connecting is
required: if it can't be written, no token is kept (`audit_unavailable`).

Never recorded: a token, a code, the verifier, the state, the link or key, or the service's
error text. Only its `error` code, from the fixed OAuth list.

### 3.7 Revocation and offboarding

- **The person disconnects.** The host calls `revoke_url` (RFC 7009) when declared, then deletes
  the link. It deletes even if revocation fails, and audits that.
- **The service refuses a refresh** (`invalid_grant`, or 400/401): the link is deleted, with
  reason `revoked`.
- **The person leaves.** A link is used only inside a call the gate admitted for that person, so
  somebody no longer admitted can't use theirs. A sweep removes what is left. It runs as a job,
  and as an operator command. For each link it asks admission what `context.person(subject)`
  answers (CONTRACT-021 rule 5):

  | Answer | What the sweep does |
  | --- | --- |
  | A person | Keeps the link |
  | `None`: not admitted | Removes it, with reason `offboarded` |
  | `unavailable` | Keeps it and asks at the next run |
  | `not_known`: they may be admitted by a group or an invitation | Keeps it. Only the person's own token could tell |

  So where a group or an invitation admits people, a leaver's tokens stay, unused, until the
  service expires them or an operator removes them with `accounts-remove <permanent id>`. There is
  no guess from how long somebody has been away (question 4). Removal revokes at the service when
  it can.
- **The release drops an account.** The sweep removes its links (`undeclared`). It also removes a
  row left `connecting` for more than ten minutes.
- **The app is destroyed.** Its links and tokens go with its stores. SD-015 (proposed) must list
  them.

## 4. What it doesn't do

- The application's own OAuth client credentials. That is an application secret.
- Any use by a scheduled job or a background run. A schedule that acts for a person stays
  deferred (ADR-018).
- Signing people in to Batten itself, the device flow, or the implicit flow.
- One person's account used for another person's call, or shared across apps.

## 5. Alternatives considered

- **Each application does it in its own server**, as the studio does now. Every application
  would redo state binding, refresh races between instances, and offboarding, and the tokens
  would sit in application memory.
- **An operator-written `PersonExchange` per service.** An exchange has no sign-in step and no
  store, so it cannot hold a refresh token.
- **A Databricks secret scope for the tokens.** Databricks keeps at most 1,000 secrets in a scope
  ([API reference](https://docs.databricks.com/api/azure/workspace/secrets/putsecret)), and each
  link needs one for as long as it lasts. Each refresh would also be a write through the
  workspace's API, and the app's service principal would need `WRITE` on the scope.
- **The application's own server keeps the tokens**, as a companion (SD-023, proposed). It is the
  first alternative above, with the same three costs.

## 6. Slices

1. Declaration, admission, routes and refresh on the local host, with SD-017's file source. Tests:
   - a callback by another person, from another session, or with a spent `state` keeps nothing;
   - with a verifier, `connect` with no assertion, or one for another account, is refused;
   - `return_to` to another site goes to the base;
   - a batch or service actor is refused;
   - a refused refresh forgets the link;
   - no token appears in audit.
2. Ledger requests, the required audit rows, and the sweep, with one test for each admission answer.
3. The Databricks host: rows, pending sign-ins, encrypted tokens with key rotation, and the refresh
   lock. With presence it waits for presence on that host (SD-036 slices 3 to 5).

## 7. Depends on

- **SD-017 (proposed)**, for slice 1: its writable file source, its reserved ids and its rule for a
  present person. This design should not be built, and its contract text not written, before
  SD-017 is settled.
- CONTRACT-001's permanent ids. The local host gives them only on a shared table installation
  today, so slice 1 also mints them for a local app that declares accounts.
- CONTRACT-027 for the ledger requests, and CONTRACT-021 for the admission answers.

## 8. Open questions

1. **Should per-person sign-in be the host's work, or an application server's?** Recommended: the
   host's. Refresh races between instances, offboarding and keeping tokens out of application
   memory would otherwise be solved again in every application.
2. **Where do tokens live on the Databricks host?** Recommended: encrypted rows from the start, not
   a secret scope with a move later. The scope's limit is on links, not people: 250 people with
   four accounts each fill it. To be decided before slice 3; slices 1 and 2 don't depend on it.
3. **Does `connect` need a present person?** Recommended: yes, wherever the host has a verifier,
   with the operator's named acceptance where it has none. The answer should be the same as
   SD-017's.
4. **Should links whose person is `not_known` be removed after some time unused?** Recommended: only
   if the operator sets a retention period, with none by default. It would be a rule about keeping
   data, not a claim that the person has left.
5. **Should the declaration choose how the client signs in at the token host?** Recommended: yes,
   `post` or `basic`, with `post` as the default (section 3.1).
6. **Should a person see, in one place, every app they have connected an account to?** Recommended:
   not in this design. Each app shows its own, and the service's own page lists every client.
