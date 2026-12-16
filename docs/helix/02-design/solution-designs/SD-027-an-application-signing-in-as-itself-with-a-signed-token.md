---
ddx:
  id: SD-027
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
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-020
      kind: informed_by
---

# SD-027: An application signing in to a service as itself with a signed token

**Status**: Proposed. Nothing in it is built. It adds a kind of `auth` to network egress
(`batten.network.egress/1`, CONTRACT-029), additively, so it adds no capability to the service
inventory. The `network-egress` entry lists it as a gap.

## 1. Why

Network egress signs a request in one of two ways:

- **`auth.secret`**: a credential the application holds, sent as it is (CONTRACT-028);
- **`auth.person`**: the signed-in person's platform token, traded for another audience by an
  exchange the operator writes (CONTRACT-017).

Some services want neither. An application installed in an organization proves who it is with a
short token it signs with its own private key. The service trades that for an access token that
lasts a while. A GitHub App's installation signs in this way:

1. sign a JWT with the app's RSA key: `iss` is the app's id, and it lasts ten minutes;
2. `POST /app/installations/{installation_id}/access_tokens` with that JWT as the bearer token;
3. use the `token` in the answer, until its `expires_at`, as the bearer token on API calls.

No person is involved, so a scheduled job can use it. A per-person account (SD-021) can't be used
by a job.

The first consumer is UX Builder Studio. An app it builds may declare a connection with auth kind
`jwt-exchange` in `umf.connect`: for example, a review board that reads an organization's pull
requests every hour as the installed app. The studio's own connector code signs and trades the
token today. It shows what the host must do:

- sign an RS256 JWT with `iat` a minute in the past (for the service's clock), `exp` ten minutes
  after that, `iss`, and `aud` when the service asks for one;
- accept the key as PEM, in PKCS#8 or PKCS#1 (`BEGIN RSA PRIVATE KEY`, as GitHub gives it);
- fill `{placeholders}` in the exchange address from declared values, such as the installation id;
- read the access token and its expiry from the answer by JSON pointer, with the expiry as an ISO
  time or seconds since 1970;
- keep the token per application and connection until a minute before it expires;
- say plainly what went wrong: the key couldn't be read, or the service refused the sign-in and
  with what status.

## 2. What does not change

- Every CONTRACT-029 rule applies to the exchange request and to every call: `https` only, an
  approved exact host, port 443, the public-address rule, no redirects, one deadline and one size
  cap, and no `Authorization` or `Cookie` from the application.
- `auth.secret` and `auth.person` are unchanged. This adds another kind beside them.
- The application never sees the private key, the signed JWT or the access token.

## 3. Design

### 3.1 Declaring it

On a connection, under `batten.network.egress/1` settings:

```json
{
  "id": "github",
  "host": "api.github.com",
  "methods": ["GET"],
  "auth": {"jwt_exchange": {
    "issuer": {"secret": {"purpose": "github-app-id"}},
    "private_key": {"secret": {"purpose": "github-app-key"}},
    "values": {"installation_id": {"secret": {"purpose": "github-installation"}}},
    "exchange": {
      "url": "https://api.github.com/app/installations/{installation_id}/access_tokens",
      "method": "POST",
      "token_at": "/token",
      "expires_at": "/expires_at"
    }
  }}
}
```

- `issuer` is a literal or a secret reference. It becomes `iss`.
- `private_key` is a secret reference, never a literal.
- `audience` is optional, a literal. It becomes `aud`.
- `values` fill `{name}` placeholders in the exchange address. Each is a literal or a secret
  reference. Every placeholder needs a value, or admission refuses the release (`invalid`).
- `exchange.url` is `https` with an exact host and no credentials. Placeholders may appear only in
  the path. Each value is percent-encoded as one path segment, so a value can't change the host or
  add a segment.
- `exchange.method` is `POST` (the default) or `GET`. `token_at` defaults to `/token` and
  `expires_at` to `/expires_at`.
- The exchange host may differ from the API host. Each is approved on its own.

### 3.2 Operator approval

| Request | Approves | Risk |
| --- | --- | --- |
| `egress/host/<exchange host>` | reaching the exchange host (existing) | external |
| `secrets/sign/<purpose>@<exchange host>` | signing with the key, for tokens sent only to that host | credential |
| `secrets/send/<purpose>@<exchange host>` | an issuer or value kept as a secret, to the exchange host (existing) | credential |
| `egress/exchange/<connection>@<host>` | sending the traded access token to one API host | credential |

As with other credentials, each needs two approvers. The local host without a ledger takes the same
pairs from `Caps.sign_hosts` and `Caps.exchange_hosts`, as it does `secret_hosts`.

### 3.3 The key stays with the host

- A purpose named as a `private_key` is for signing only. `secrets.resolve` refuses it as
  `permission_denied`, for Python hooks too, and nothing is read. A release that names the same
  purpose as a `private_key` and as anything else (another connection's `auth.secret`, an issuer or a
  value) is refused at admission.
- The key is read when a token is needed and is held only while signing. It is never in a reply,
  an error, a log or an audit record.
- Signing is RS256 (RSASSA-PKCS1-v1_5 with SHA-256), with a key of at least 2,048 bits. The core
  package has no RSA code, so signing comes from an optional extra (`cryptography`). A host
  without it refuses a release that declares `jwt_exchange` at admission
  (`capability_unavailable`), rather than failing on the first call.

### 3.4 Getting and keeping the token

For a call on a connection with `auth.jwt_exchange`:

1. **A kept token.** If the host holds a token for this application and connection that is good
   for more than 60 more seconds, it uses it.
2. **Otherwise, sign.** The claims are `iss`, `iat` (now minus 60 seconds), `exp` (`iat` plus 600)
   and `aud` when declared. Nothing else goes in.
3. **Trade.** The host sends the exchange request with `Authorization: Bearer <jwt>`,
   `Accept: application/json` and no body, through the egress transport, under the same rules.
   The reply is capped at 64 KiB. The exchange counts against the call's `timeout_ms`, and when no
   time is left the call is not sent.
4. **Read the answer.** The token is the string at `token_at`. The expiry at `expires_at` is an
   ISO 8601 time, or a number of seconds since 1970. A number over 10¹² is read as milliseconds.
   With no expiry, or one the host can't read, the token is kept for ten minutes, the life of the
   JWT that got it.
5. **Keep it** in host memory, per application and connection, until a minute before it
   expires. It's never written down. On Databricks each instance keeps its own, so two instances
   may each hold one. Services that issue installation tokens allow that.
6. **Send** it as `Authorization: Bearer` to the connection's approved host.

Two calls that need a token at the same moment share one exchange. A `401` from the API host
drops the kept token, so the next call trades again. The call that got the `401` is not retried.

### 3.5 Who may use it

Any actor the operation admits: a person, a service actor, or the batch actor of a scheduled job or
background run (CONTRACT-020/021). This is what sets it apart from SD-021's per-person accounts. The
calls go out as the application, so the operator should approve it only where the application
itself may read the service's data. The token is shared by every actor of the application. It is
never shared across applications.

### 3.6 Failures

They are plain, and they name no value.

| Condition | Error | Reason |
| --- | --- | --- |
| The key can't be read as a PEM RSA private key, or is under 2,048 bits | `sign_in_failed` | `key_unreadable` |
| A secret for the issuer or a value is missing | `sign_in_failed` | `secret_missing`, with the purpose |
| The exchange answers other than 2xx | `sign_in_failed` | `exchange_refused`, with the status |
| The answer has no string at `token_at` | `sign_in_failed` | `no_token` |
| The exchange times out, or the reply is too large | `egress_limit` | as today |
| The exchange host or signing pairing isn't approved | `capability_unavailable` at admission, `permission_denied` once revoked | as today |

`sign_in_failed` isn't retried by the host. The caller decides. The service's error body is never
passed on or captured.

### 3.7 Audit

The exchange is captured as a call, `egress:<connection>:sign-in`, with the method, status and
duration. Calls are captured as today. A kept token being used isn't an event. Never captured: the
key, the JWT, the access token, the exchange address once filled, and the values.

## 4. What it doesn't do

- Algorithms other than RS256, or keys other than RSA. ES256 can be added as another `alg`.
- OAuth 2 client credentials (`grant_type=client_credentials` with a client secret). That is a
  separate kind, and the studio declares it apart.
- A per-person token. That is SD-021.
- Keeping tokens across restarts, or sharing them between instances.
- Signing anything else with the key, or letting a hook sign.

## 5. Alternatives considered

- **The application signs in its own code.** A Python hook can `reveal()` the key and sign. Then
  the key is in application memory, and every application redoes the caching. A TypeScript hook
  can't do it at all, because it gets no secrets (SD-007).
- **An operator-written exchange per service**, as `PersonExchange` is for `auth.person`. It would
  work, but it's code for each service. The GitHub-style exchange is the same everywhere except for
  a few names, which the declaration gives.
- **A long-lived token kept as a secret** (a personal access token). It's simpler, but it belongs to
  a person, outlives the installation and can't be scoped to it.

## 6. Slices

1. The declaration, admission, signing, the exchange, the kept token and the failures on the local
   host, with `Caps.sign_hosts` and `Caps.exchange_hosts`. Tests: the claims and header are exactly
   as above; a PKCS#1 key and a PKCS#8 key both sign; a placeholder value with `/` stays in one
   segment; `resolve` of the key's purpose is refused; a token is reused until a minute before it
   expires; a `401` drops it; a refused exchange names its status and nothing else; a job's batch
   actor can call; nothing secret appears in audit.
2. The ledger requests (`secrets/sign`, `egress/exchange`) and the Databricks host.

## 7. Depends on

- CONTRACT-028 for the secret purposes and CONTRACT-027 for the ledger requests.
- An optional dependency on `cryptography`, under CONTRACT-003's rules for third-party packages.

## 8. Open questions

1. Should the host retry once after a `401`, with a fresh token, for methods that are safe to
   repeat?
2. Should the exchange be declared once and named by several connections, as SD-021 declares
   `accounts`, so two connections to one installation share a token?
3. Should a host that keeps state across instances (Databricks) share the token, so one exchange
   serves every instance?
