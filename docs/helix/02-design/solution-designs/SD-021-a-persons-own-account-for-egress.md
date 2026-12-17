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
---

# SD-021: A person's own account at another service, for egress

**Status**: Proposed. Nothing in it is built. The service inventory lists it as a `requested`
capability (`person-accounts`, `batten.network.accounts/1`), with this design as its record.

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
  "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
  "token_url": "https://oauth2.googleapis.com/token",
  "revoke_url": "https://oauth2.googleapis.com/revoke",
  "client_id": {"secret": {"purpose": "google-client-id"}},
  "client_secret": {"secret": {"purpose": "google-client-secret"}},
  "scopes": ["https://www.googleapis.com/auth/calendar.readonly"],
  "params": {"access_type": "offline", "prompt": "consent"}
}]
```

- `client_id` is a literal or a secret reference. `client_secret` is a secret reference, or
  absent for a public client.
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
`Caps.account_hosts`, as it does `person_hosts`.

### 3.3 Host routes

Beside the session routes, under the app's base path (`/apps/<slug>` on SD-013's host, the root
on Databricks). All are for the signed-in person only.

| Route | Answer |
| --- | --- |
| `GET /api/accounts` | each declared account: id, title, `connected`, when, and the scopes the service granted |
| `POST /api/accounts/<id>/connect` `{return_to}` | `{address}`: the service's sign-in page |
| `GET /api/accounts/callback?code&state` | trades the code, then `303` to `return_to` with `account=<id>&outcome=connected\|refused\|failed` |
| `DELETE /api/accounts/<id>` | disconnects: revokes at the service when it can, then forgets |

- **Starting.** `POST` needs the exact `Origin` and JSON. The host makes a 32-byte `state` and a
  32-byte PKCE verifier. It keeps a pending record by the state's hash: app, account, subject,
  verifier, `return_to`, and ten minutes. A record is used once.
- **Coming back.** The callback passes the same gate as any page. The signed-in subject must
  equal the pending one; if not, the record is spent and nothing is kept. An `error` from the
  service ends as `refused`. The code goes to `token_url` through the egress transport, with
  the same address rule, no redirects, the connection deadline and a 64 KiB reply cap.
- **Where back is.** `return_to` must be a path under the app's base. Anything else becomes the
  base. The `redirect_uri` is built from the operator's `public_origin`, never from the request's
  `Host`. One callback serves every account of an app, so the operator registers one address.

### 3.4 Where tokens live

Tokens live in a writable secret source (SD-017's `WritableSecretSource`), in a namespace per
subject:

- **Key.** `{app}--account--{account}--{h}`, where `h` is an HMAC-SHA256 of the subject under a
  host key the operator binds. A list of keys does not say who connected.
- **Value.** `{access_token, refresh_token, expires_at, scope, connected_at}` as JSON.
- **Index.** A row per link, with app, account, subject, connected and last used, and no token.
  It drives the account list and offboarding.

| Host | Tokens | Pending sign-ins and index |
| --- | --- | --- |
| Local | the file source under the app's store, `0600` | the app's store |
| Databricks | a secret scope only for person accounts; the App's service principal may write it | the PostgreSQL stores schema, so any instance can take the callback |

The operator never binds that scope to an application purpose, so `batten.secrets.resolve`
cannot read it.

### 3.5 Sending as the person

For a connection with `auth.account`:

1. The actor must be a signed-in person. A batch or service actor is `permission_denied`
   before anything is read.
2. No link, or a link the service will no longer refresh: `account_not_connected`. The page
   can show "Connect your Google Calendar account".
3. A token that expires within 60 seconds is refreshed at `token_url` first. On Databricks a
   PostgreSQL advisory lock per link keeps two instances from spending one rotating refresh token
   twice. The refresh counts against the connection's `timeout_ms`.
4. The token goes as `Authorization: Bearer`, to an approved API host only. The token host only
   ever receives client credentials, codes and refresh tokens.

### 3.6 Audit

Recorded: `accounts:connect|disconnect|refresh|remove:<account>`, the actor, the app and the
outcome. A removal carries its reason (`revoked`, `offboarded`, `undeclared`). Egress calls are
captured as today, with the account id.

Never recorded: a token, a code, the verifier, the state, the key, the HMAC, or the service's
error text. Only its `error` code, from the fixed OAuth list.

### 3.7 Revocation and offboarding

- **The person disconnects.** The host calls `revoke_url` (RFC 7009) when declared, then deletes
  the link. It deletes even if revocation fails, and audits that.
- **The service refuses a refresh** (`invalid_grant`, or 400/401): the link is deleted, with
  reason `revoked`.
- **The person leaves.** A sweep removes the links of subjects the host no longer admits. It runs
  at start, daily, and as an operator command. Off the roster means removed. A person admitted
  by group (SD-022) is removed when not seen for `account_idle_days` (default 30). Removal
  revokes at the service when it can.
- **The release drops an account.** The sweep removes its links (`undeclared`).
- **The app is destroyed.** SD-015's destroy removes the namespace and the index.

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
- **Encrypted rows in the stores schema** under a key from the secret store. This scales past a
  secret scope's limits, but adds key rotation. It could be a second source kind later.

## 6. Slices

1. Declaration, admission and routes on the local host, with the file source and refresh. Tests:
   a callback by another person keeps nothing; `return_to` to another site goes to the base; a
   batch actor is refused; a refused refresh forgets the link; no token appears in audit.
2. Ledger requests, the audit records, and the offboarding sweep.
3. The Databricks host: pending sign-ins and the index in the stores schema, the secret scope,
   and the refresh lock.

## 7. Depends on

- SD-017 for a writable secret source (its file source, then its Databricks scope).
- CONTRACT-027 for the ledger requests, and SD-013 for the app base path on a host of many apps.

## 8. Open questions

1. Should the declaration choose how the client authenticates at the token host (`post` or
   `basic`)? The studio sends the secret in the form body.
2. At what number of linked people should the Databricks host keep tokens in encrypted rows
   instead of a secret scope?
3. Should a person see, in one place, every app they have connected an account to?
