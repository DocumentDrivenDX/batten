---
ddx:
  id: SD-039
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-017
      kind: informed_by
    - id: CONTRACT-028
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: SD-034
      kind: informed_by
    - id: SD-035
      kind: informed_by
    - id: ADR-024
      kind: informed_by
---

# SD-039: Sign-in through operator-registered OIDC issuers

**Status**: Proposed, with the merge on the verified email (section 9). One question on that
merge is open to the owner (section 9), alongside renewal-key and groups questions added with this
revision. Nothing is built. This record is written for the host without Databricks (accepted design
`batten-outside-databricks.md`, 2026-12-25; SD-047) and holds for a host connected to a workspace as
well. It does not depend on SD-038 or SD-040, which remain proposals; passages that only concern a
host connected to a Databricks workspace are marked **Proposed (connected host only)**. On 2026-12-25
the owner allowed Batten to keep an encrypted key that renews a person's sign-in (`"Yes, until they
sign out or the session ends"`). Batten is read at `24080727`.

## 1. The question

A Batten host without Databricks has no platform proxy to sign people in. Applications on it serve
people who sign in through a company's own OpenID Connect identity provider (and external people who
join by invitation, SD-034), and must pass the same gate, roles, entitlements and audit as on every
host. The same sign-in source also holds for a host connected to a Databricks workspace.

Principles from section 3 of the accepted design (`batten-outside-databricks.md`, 2026-12-25):

- The host checks the sign-in itself, with a company's sign-in service over OpenID Connect. A person
  is the pair of issuer and subject, never the email address.
- A header in which a proxy names the person is refused if it is not signed.
- Groups come from the sign-in. If it reports none, roles are given by invitation or by the
  operator's list.
- The rights inside the application's own tables work as today: they stand in PostgreSQL and not in
  Unity Catalog.
- **The application never stands in for the person.** If something needs the rights of the person
  and the person has no Databricks sign-in (or no credential for that capability), it is refused.
  The host never reads it with its own rights instead. Otherwise everybody would see what the
  application may see.
- **Proposed (connected host only):** Databricks can exchange the token of another sign-in service
  for one of its own. That could bring the person's rights back to a connected host. It works only
  if the company sets it up and the person exists in Databricks. Nobody has tried it with Batten. It
  is not part of this design; it would be a proof of its own.

What is asked:

1. **Registered issuers, chosen by the operator.** Any OpenID Connect issuer; the first deployment needs one, an
   external-customer identity tenant where people sign up with an emailed one-time passcode.
2. **The authorization-code flow with PKCE**, and a host session cookie: host-only, `Secure`, `HttpOnly`,
   `SameSite=Lax`.
3. **CSRF and origin checks, and sign-out.**
4. **The subject is `(issuer, subject)`, never an email.** The verified email is read only for the invitation
   match of SD-034 and the merge of 3.10.
5. **Unsigned platform or proxy headers naming a person are refused.** There is no operator option to trust
   unsigned headers: the host selects `OidcSignIn` from its platform/approved settings.
6. **The operator declares which issuers may hold which roles**, so a staff role can never be held by a subject of a
   customer tenant.

Acceptance: a tampered or expired token, a wrong audience and a forged header are refused; sign-out ends the
session (and deletes any encrypted renewal key).

## 2. What exists today

Paths are in `packages/batten-local/src/batten/hosting/` unless given.

- **The Databricks host** reads `X-Forwarded-Email`, `X-Forwarded-User`, `X-Forwarded-Access-Token` and
  `X-Forwarded-Host` in `databricks/_forwarded.py` and `databricks/identity.py`. `identify(request)` answers an
  `Actor` or a refusal reason (`absent`, `ambiguous`, `malformed`, `unknown`, `mismatch`), and
  `databricks/_gate.py` audits the reason and answers the uniform `403`. The gate also checks the host header and,
  for every method but `GET` and `HEAD`, that `Origin` is exactly the App's origin.
- **Admission** is above that: the roster, the admitting groups (SD-022, with the person's token and a 60-second
  read), and invitations (SD-034, the invited door in `invited/`, given a `Person(subject, user_id, email)`).
- **What outlives a request asks again**: an agent turn at each gate, and a stream at each event and each 15-second
  heartbeat, call `still_admitted` (SD-022 3.5).
- **The local host** signs in its fixture people with a random cookie, `batten_local`, held in memory
  (`batten/asgi/_identities.py`, `LocalIdentities`); its routes call `resolve(cookie)`.
- **The stores schema** (ADR-021), component `identity`, holds the login pins, `invitations`,
  `invitation_admissions` and `people_seen`.
- **The locks.** The `databricks-apps` lock already holds `cryptography` 51.0.1 with `cffi` and `pycparser`, through
  `google-auth` under `databricks-sdk`. The `local` lock holds none of them. No lock holds a JOSE or JWT library;
  `pyjwt` is in the development environment only, through `mcp`.

So there are two ways of learning who a caller is, written twice, and no third.

## 3. The design

### 3.1 One identity seam for every host

Every host gate asks one question of one interface, `IdentitySource`, which this record defines
directly without depending on SD-038:

```python
class IdentitySource(Protocol):
    sign_in: str | None
    """The path a browser with no session is sent to; None for sources with no sign-in route."""

    async def identify(self, request: Request) -> SignedIn | str: ...
    async def still_signed_in(self, session: str) -> bool: ...
    def routes(self) -> Sequence[BaseRoute]: ...
    def ready(self) -> bool: ...


@dataclass(frozen=True)
class SignedIn:
    issuer: str                # who vouched: a registered issuer, the local host, or a platform
    subject: str               # the issuer's stable subject, never an address
    session: str               # opaque; sign-out ends it
    expires: datetime | None   # timezone-aware UTC; None when the source sets no end
    email: str | None          # only an address the issuer verified; used for invitations and merge
    groups: tuple[str, ...]    # groups the sign-in reported; empty when it reports none
```

This record implements one source behind it, `OidcSignIn`. What it gives each part of that shape:

- `identify` reads the session row (3.4) and answers `SignedIn` or one of the reasons of 3.4.
- `SignedIn`: `issuer` is the registered issuer URL; `subject` is the ID token's `sub`; `session` is the session
  handle of 3.4; `expires` is the session's absolute expiry, a timezone-aware UTC time, never `None`; `email` is the
  token's email, only as 3.6 allows; `groups` are the groups reported by the sign-in (empty when none are reported).
  **`SignedIn` carries no person token and no renewal key.** Any encrypted renewal key stays in PostgreSQL (3.4) for
  host-internal token renewal and exchange only, never in `SignedIn` and never exposed to application code.
- `still_signed_in` reads the same row (3.8).
- `ready` is the flag of 3.5: set once every issuer has been fetched once, and never cleared.
- `routes` are the routes of 3.3, under `/_batten/sign-in/`.
- `sign_in` is `/_batten/sign-in/`, the entry route of 3.3. The gate sends a `GET` with no session whose `Accept`
  prefers `text/html` there with `303`, the requested path as `return`; with one issuer the entry goes straight on to
  that issuer, and with more it shows a page with one link per issuer.

Every host runs exactly one identity source. On the host without Databricks, the host selects `OidcSignIn` from its
host configuration and approved settings, with no fallback to unsigned headers. **Proposed (connected host only,
SD-038):** moving the existing Databricks Apps headers source and local fixture source behind the same seam and
choosing between Apps and `databricks-container` via two Batten launchers with no default platform is SD-038's
proposal (not required by this record).

**The host, not the source, turns `SignedIn` into an `Actor`.** Roles come from three paths in order:

- **Groups from sign-in:** when the issuer reports groups, the host maps them into declared roles through the
  operator's approved settings.
- **Invitations and operator's list (roster):** when the issuer reports no groups, roles are given by invitation
  (SD-034, section 3.10) or by the operator's approved list (roster). The issuer-per-role rule (3.7) applies to all
  admitted roles.
- **Proposed (connected host only, SD-038/SD-040):** refusing any roster entry at start on the Databricks-connected
  container host in the first release (limiting that host to invitations only) applies only to that connected host,
  not to the host without Databricks.

**Application table rights** stand in PostgreSQL and not in Unity Catalog (design section 3).

**The application never stands in for the person.** If a capability or operation requires the rights of the person
and the person has no credential for it (for example, no Databricks sign-in on a connected host, or no exchanged
audience token on the host without Databricks), the call is refused (`permission_denied`). The host never falls back
to the application's or service principal's own rights.

**Proxy and platform headers.** A header in which a proxy names a person is refused if it is not signed. The gate
never reads an `X-Forwarded-*` identity header or `X-Forwarded-Access-Token`, and removes them from the request
before the application sees it, as the Databricks gate removes the token header today, so an application's own routes
cannot trust them by mistake either. There is no operator option to trust unsigned headers, and a signed front-proxy
assertion source (for example Access, IAP, or a load balancer's signed OIDC header) is not part of this record.

**Proposed (connected host only):** Databricks token exchange (exchanging a token from the company's OIDC service for
a Databricks token) could restore a person's Databricks rights on a connected host if the company sets it up and the
person exists in Databricks. Nobody has tried it with Batten; it is outside this design and would be a proof of its
own.

### 3.2 What the operator registers

The approved environment gains `access.signIn`:

```json
{
  "signIn": {
    "issuers": [
      {
        "id": "customers",
        "issuer": "https://issuer.example/tenant-id/v2.0",
        "clientId": "00000000-0000-0000-0000-000000000000",
        "clientSecret": {"secret": "sign-in-client"},
        "scopes": ["openid", "email"],
        "email": "claim",
        "roles": ["client", "member"]
      }
    ],
    "idleHours": 12,
    "maxDays": 7
  }
}
```

- `id` is the operator's name for the issuer, used in the sign-in route and the audit. It never goes into a stored
  subject: renaming it changes nobody's identity.
- `issuer` must be `https`, and must equal the `issuer` of the discovery document at
  `<issuer>/.well-known/openid-configuration` exactly.
- `clientId` is recorded at the issuer's first sign-in, in `sign_in_issuers` (3.4). **A start whose `clientId`
  for an issuer differs from the recorded one is refused**, naming both, until the operator runs the audited
  command `sign-in-client <id> <clientId>`, which records the new one. The operator guide says, where it describes
  registering an issuer: changing `clientId` can give every person from that issuer a new subject (3.6). Each is
  then a new pair with an address batten holds. Where the token states `email_verified: true`, each person is
  merged back into their earlier self at their next sign-in (3.10). Where it does not, as expected of the first
  deployment's issuer, nobody from it holds a current address (only a stated email writes one, 3.10), so every
  returning person is a new person, with none of their admissions, rows or history, and must be invited again or
  linked by hand with `person-link`, unless the owner's answer to the question of section 9 lets a trusted email
  count on both sides of the merge. The start check stays for that reason.
- `clientSecret` names a secret the host reads through CONTRACT-028 (through the host's configured secrets binding,
  e.g. `directory:` mounted secret files on the host without Databricks, per SD-043), at each code exchange, so a new
  secret takes effect without a restart. The client authenticates with `client_secret_basic`.
- **Groups (optional).** If the issuer reports groups in its sign-in claims, the host reads them for role mapping. If
  it reports none, roles come from invitations (3.10) or the operator's approved list (roster). Exact claim name and
  overage handling are open questions (section 9).
- **Renewal (optional).** When a host needs to renew a person's sign-in token past its ~1 hour lifetime (for example
  for governed company tables in CONTRACT-017), the operator enables renewal for that issuer, requesting
  `offline_access` and keeping the encrypted renewal key in PostgreSQL (3.3, 3.4). When renewal is not enabled,
  `offline_access` is not requested and any access or refresh token is dropped. The encryption key for renewal keys
  is supplied through the host's secrets binding, never stored in PostgreSQL.
- `email` is `"claim"`, the default (the address is verified only when the token says `email_verified: true`),
  `"issuer"` (the operator attests that the issuer verifies every address it issues, so a token without the claim is
  taken as verified) or `"never"` (the issuer's email is never read, and nobody from it can redeem an invitation
  with an address). `"issuer"` is off unless the operator sets it for that one issuer. **It is planned as needed for
  the first deployment**: in a test tenant of the kind it will use, the ID token of a person who signed up with an
  emailed code carried `iss`, `sub`, `oid` and `email`, and `email_verified` was not recorded. The claims run
  (section 6, run A) confirms it, and tries a personal Microsoft account too. If it confirms, setting `"issuer"`
  for that issuer is the owner's decision then, not the operator's alone. `"issuer"` lets an unstated email redeem
  an invitation; whether it may also merge a new sign-in into an earlier person is the open question of section 9,
  and until it is answered it may not (3.10).
- `roles` are the roles a subject of this issuer may hold (3.7).
- `idleHours` and `maxDays` bound a session (3.4). They are operator settings, 12 hours idle and 7 days in all by
  default, and may not be set over 24 hours idle or 30 days in all. A person deleted only at the identity provider
  keeps their batten session until it expires, because batten does not ask the issuer again; so the operator's
  offboarding runbook ends the person in batten first, which acts at the next call (3.8). **Where people are
  removed at the identity provider and not in batten, the operator sets `maxDays` to 1.** The issuer usually signs a
  returning person in again without a prompt, so a short limit costs people little.

The start is refused when `access.signIn` is given on a host whose source is not `OidcSignIn`, when it is missing
on one whose source is, when two issuers share an `issuer` URL or an `id`, when a role is not declared by the
release, when an issuer's `clientId` differs from the recorded one, when renewal is enabled without a configured
encryption key outside the database, or when the stores binding lacks `identity` and `audit`. **Proposed (connected
host only, SD-038/SD-040):** refusing a roster entry in the environment applies only to the Databricks-connected
container host in its first release.

The host's origin is the operator's, in the approved host configuration, never taken from a request. Each issuer has
**exactly one redirect URI, a path of its own**: `<origin>/_batten/sign-in/callback/<id>`, which the operator
registers with that issuer. A path per issuer is the standard defence against a code from one issuer being sent to
another's callback; it is fixed now so that the address registered with the first issuer never changes when a
second is added.

### 3.3 The flow

Every route answers with `Cache-Control: no-store`.

0. **Entry**: `GET /_batten/sign-in/?return=<path>`, the source's `sign_in` path (3.1). It applies the return rule
   below first, so a `return` that fails it is `/` from here on. With one registered issuer it answers `303` to that
   issuer's start, keeping `return`. With more, it answers a static page with one link per issuer, each to that
   issuer's start with `return` percent-encoded in the query and the issuer's `id` escaped as HTML text. It writes
   nothing.
1. **Start**: `GET /_batten/sign-in/{id}?return=<path>`.
   - `return` must be a path on this host (the **return rule**, applied at the entry and again here): its first
     character is `/` and its second character is neither `/` nor `\`; it has no control characters and at most 1024
     bytes. So `/a/b` is kept, and `//elsewhere` and `/\elsewhere` are not. Anything else becomes `/`. It is the
     only redirect target batten ever takes from a request.
   - The host makes a 256-bit `state`, a 256-bit `nonce` and a PKCE verifier (43 to 128 characters; method `S256`
     only), and stores one **attempt**: the SHA-256 of `state`, the nonce, the verifier, the issuer, the return
     path, and an expiry 10 minutes ahead.
   - It sets a pre-session cookie `__Host-batten-attempt` holding the state (`Secure`, `HttpOnly`, `SameSite=Lax`,
     `Path=/`, `Max-Age=600`) and redirects to the issuer's authorization endpoint with `response_type=code`,
     `response_mode=query`, the client id, the redirect URI, the scopes, `state`, `nonce` and the PKCE challenge.
   - When more than 10,000 attempts are open for the application, a new start is refused with `503`; the sweep
     removes expired ones.
2. **Callback**: `GET /_batten/sign-in/callback/{id}?code=…&state=…`.
   - The `state` in the query must equal the one in the cookie, in constant time, and must find an open attempt
     for the issuer `{id}`, which is consumed in the same statement (it can be used once). Otherwise the answer is
     the uniform refusal and the audit says `state_mismatch` or `attempt_unknown`. When the issuer's discovery
     document advertises `authorization_response_iss_parameter_supported`, the callback's `iss` must equal the
     registered issuer ([RFC 9207](https://www.rfc-editor.org/rfc/rfc9207)), or the audit says `issuer_mixup`.
     An `error` from the issuer is audited as `issuer_error` with its code only, never its description.
   - The host exchanges the code at the token endpoint, with the verifier, the redirect URI and the client secret.
     - **When renewal is enabled for the issuer** (owner-allowed, 2026-12-25: `"Yes, until they sign out or the session ends"`):
       the start request may include `offline_access`, and the host may keep the renewal key (refresh token)
       **encrypted in PostgreSQL** in the session row (3.4) for as long as the session lasts. **The encryption key is
       not in the database** (it comes from the host's configured secrets source outside PostgreSQL). The renewal key
       is deleted when the person signs out or the session ends (3.4, 3.8). Neither the renewal key nor any renewed or
       exchanged token is exposed to the application, put in `SignedIn`, or logged or audited. Downstream providers
       receive only audience-scoped tokens made for them (CONTRACT-017).
     - **When renewal is not enabled for the issuer**: `offline_access` is not asked for, and any access token or
       refresh token in the answer is dropped, never stored or logged.
   - It verifies the ID token (3.5). On success it creates a session (3.4), clears the attempt cookie, sets the
     session cookie and redirects to the attempt's return path. **If the browser already held a live session, that
     row is ended** (`ended_reason = 'replaced'`) and its encrypted renewal key is deleted, not only overwritten in
     the cookie, so a shared machine keeps no earlier person's session.
3. **Sign-out**: `POST /_batten/sign-in/out`, with the gate's `Origin` check. It ends the session and deletes any
   encrypted renewal key (3.4), clears the cookie, and answers `303` to the issuer's `end_session_endpoint`, if its
   discovery document has one, with the client id and `post_logout_redirect_uri=<origin>/`, or to `/` if not. No ID
   token is kept, so no `id_token_hint` is sent; whether the issuer then signs the person out without a prompt is
   checked against the real issuer (section 6). Sign-out is never a `GET`, so no page elsewhere can sign a person out.

ID tokens never come from the browser: there is no implicit or hybrid flow and no `form_post`. The only token batten
verifies is the one it fetched itself over TLS from the issuer's token endpoint.

### 3.4 Sessions

**A session is a row in the stores schema, and the cookie holds only a random id.**

- The cookie is `__Host-batten-session`: 256 random bits, `Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`, no
  `Domain`. The `__Host-` prefix makes browsers refuse it unless it is host-only, `Secure` and at `/`. It has no
  `Max-Age`: it ends with the browser or with the row.
- The row holds the SHA-256 of the id (never the id), the issuer, the subject, the email or none and whether the
  token stated it verified (`email_verified` as the JSON boolean `true`), both exactly as the sign-in's token gave
  them, any groups reported at sign-in, an optional encrypted renewal key (nullable; encrypted with a key not stored
  in the database, kept only when renewal is enabled for the issuer and cleared when the session ends), the creation
  time, the last-seen time, the idle and absolute expiry, and when and why it ended.
- `identify` hashes the cookie and reads the row by its key (one round trip per request, on every instance; it does
  not read or decrypt the renewal key). **Proposed (connected host only, SD-040):** reading the session row in one
  statement together with SD-040's removal read and table-model digest read (SD-040 3.6 and 3.8) applies to the
  two-host connected deployment. A row that has ended or expired, or is not there, is `session_ended`,
  `session_expired` or `no_session`. A cookie that is not 43 URL-safe characters is `malformed` and reads nothing.
- The last-seen time is written at most once a minute per session, so the idle expiry moves without a write per
  request.
- A subject holds at most 20 live sessions. The 21st ends the oldest and deletes its encrypted renewal key.
- Sign-out, idle or absolute expiry, replacement, eviction, or `person-end` sets `ended_at` and `ended_reason` once
  (the column is set-once by the same trigger as `revoked_at` and `removed_at`, SD-034 5.5) and **immediately sets
  the encrypted renewal key to `NULL`** (never kept for the 30-day sweep window). The sweep, as the operator's login,
  deletes rows that ended or expired more than 30 days ago (and clears any expired row's renewal key if not already
  cleared).
- **Grants on the host without Databricks:** only the host's runtime role holds `SELECT` and `INSERT` on
  `sign_in_sessions` and `UPDATE` of `last_seen`, `ended_at`, `ended_reason` and the encrypted renewal key column
  only; `SELECT`, `INSERT` and `DELETE` on `sign_in_attempts`; `SELECT` and `INSERT` on `sign_in_issuers`.
  **Proposed (connected host only, SD-038/SD-040):** where the stores schema is shared by a Databricks App host and a
  connected container host on one Lakebase database (SD-040), only the container host's service-principal role (made
  with `databricks_create_role`; `stores-migrate --person-only-login` makes it a member of the second runtime role,
  SD-040 3.3, 3.9) receives those sign-in grants, and the App's login is granted nothing on them, so a staff host
  cannot create a session for an outside subject.

**Why no cookie signing key.** The request expected cookie signing keys from the operator and a rotation for them.
A signed cookie lets a host trust a session without a read; batten reads anyway, because sign-out must end the
session on every instance at the next call. With a random id looked up in the ledger, a forged cookie finds nothing,
and there is no key to hold, leak or rotate. If the ledger cannot be read, the request is refused
(`session_unavailable`), as SD-022 refuses on a failed pin read.

**Why an encrypted renewal key in PostgreSQL (and not in the cookie).** Identity tokens typically last about an hour,
whereas a Batten session lasts up to 7 days by default. On 2026-12-25 the owner allowed Batten to keep an encrypted
key that renews a person's sign-in (`"Yes, until they sign out or the session ends"`). Keeping it encrypted in
PostgreSQL with its encryption key outside the database (in the host's secrets binding) keeps the token off the
browser, lets sign-out and `person-end` delete it immediately across all instances, and prevents a database dump alone
from exposing renewal credentials.

**Attempts** are rows of their own, in the same component, keyed by the SHA-256 of the state, consumed by a single
`DELETE … RETURNING`, so a replayed callback finds nothing on any instance.

**Three new tables** in PostgreSQL 18 (the stores schema, component `identity`): `sign_in_attempts`,
`sign_in_sessions`, and `sign_in_issuers` (issuer, client id, first sign-in), added by a stores migration and run by
the operator's commands, as every stores migration is. The serving host never migrates.

### 3.5 Verifying the ID token

The verifier is about 150 lines over `cryptography`, and accepts exactly one algorithm.

1. The token has three base64url parts, at most 16 KiB in all, each canonical (re-encoding the decoded bytes gives
   the same text); anything else is `token_malformed`. Header and claims are parsed by the strict JSON rule below.
2. The header is JSON with `alg` equal to `RS256` and a `kid`; any other `alg`, `none` included, or a `jku`, `jwk`,
   `x5u`, `x5c` or `crit` header is `token_alg`. The algorithm is never chosen from the header: the header is only
   compared with the one the verifier knows.
3. The key is the issuer's JWK with that `kid`: `kty` `RSA`, `use` `sig` or absent, `alg` `RS256` or absent,
   modulus from 2048 to 8192 bits, exponent odd and from 65537 to 2^32, `n` and `e` canonical base64url. A key that
   fails any of these, or whose numbers cannot be decoded, is left out of the set when it is read; a set with two
   keys of one `kid` is refused whole. A key without a `kid` is never used, so **an issuer that publishes keys
   without a `kid` is not supported**. The signature is checked with PKCS#1 v1.5 and SHA-256. A failure, and a
   `kid` the set does not hold after the one refetch below, is `token_signature`; no key set held yet is
   `issuer_keys`.
4. The claims: `iss` equals the registered issuer; `aud` is the client id, or a list whose only member is the
   client id, since batten trusts no other audience and OIDC Core 3.1.3.7 says to reject a token that lists one;
   `azp`, if present, is the client id; `exp` is in the future and `iat` not in the future, each within the skew;
   `nbf`, if present, is past; `iat` is at most 10 minutes old; `nonce` equals the attempt's, in constant time; `sub` is
   1 to 255 printable characters. The failures are `token_issuer`, `token_audience`, `token_expired`,
   `token_not_yet`, `token_nonce` and `token_subject`. A claim of the wrong type, for example a time that is not a
   finite number within float range or a string where a number belongs, is `token_claims`.
5. **Clock skew is 60 seconds**, both ways. The host's clock is the platform's.

Every failure refuses the sign-in with the uniform refusal and creates nothing; the reason goes to the audit record
only, at most ten times a minute each, as the gate's other reasons. **No input makes `verify` raise**: any other
error while parsing or checking is a refusal (`token_malformed`), never an exception, so a caller never answers
`500` and no error report carries the token.

**One strict JSON rule** for the token's header and claims, the discovery document and the key set: no duplicate
members, no `NaN` or infinity, nesting at most 32 deep, numbers within float range, and every string valid Unicode
that encodes to UTF-8 (a lone surrogate is refused). A discovery document or key set that breaks it is a failed
fetch.

**Why a second line of defence is enough.** The only token batten verifies is one the host fetched itself, over
TLS, from the token endpoint; OIDC Core 3.1.3.7 lets TLS stand in for the signature check in this flow. So algorithm
confusion is reachable only through a compromised issuer or broken TLS, and the verifier is a second line. A JOSE
library would replace about 40 lines (base64url, JSON, picking the algorithm) and none of the OIDC checks (nonce,
`azp`, the age of `iat`), which are written either way. Slice 2 still gets a security review of its own.

**The three calls.** Batten makes three kinds of call only (discovery, keys, token exchange), with the standard
library, each with a 10-second time-out and a 64 KiB answer limit.

- **TLS** is verified against the locked `certifi` bundle by default, so the trust store changes only with a lock
  change. An operator may name another bundle file (for example behind an inspecting egress proxy). On Databricks
  hosts, the existing variable is `BATTEN_LAKEBASE_CA_FILE` (kept because shipped code and operator guides already
  read it); **proposed (connected host only, SD-038):** sharing `BATTEN_LAKEBASE_CA_FILE` between Lakebase and
  issuer calls applies on the connected host. What to name the CA bundle setting on the host without Databricks is an
  open question (section 9).
- **No redirects** are followed on any of the three calls; a `3xx` is a failure.
- **Proxies from the environment are honoured**: `HTTPS_PROXY` and `NO_PROXY`, through the standard library's
  proxy handler. HTTPS goes through a proxy as a `CONNECT` tunnel, and TLS is checked end to end against the bundle
  above, so a proxy cannot alter discovery, keys or tokens; a proxy that inspects TLS works only with an operator
  bundle that trusts it. Both variables are tested.
- **Every endpoint the discovery document names** (`authorization_endpoint`, `token_endpoint`, `jwks_uri`,
  `end_session_endpoint`) must be `https`. A document that names another scheme is refused whole. **The endpoints
  may be on other hosts than the issuer, and private addresses are not filtered.** That rests on the operator's
  choice of issuer, on TLS against public roots, and on the calls being a `GET` whose answer is only parsed as a
  document or keys, and a token exchange with the client's own secret; it is accepted. **The condition that makes
  it safe: a failed fetch audits only its reason and the answer's status, never the answer's body**, so an
  unexpected endpoint reflects nothing into the audit or the logs. A test asserts it.

**Issuer keys and readiness.** From start, the source fetches each issuer's discovery document and key set in the
background, retrying with backoff (from 1 second, doubling, at most 60 seconds). **Every failure of a fetch, of any
kind, is a failed fetch with backoff**; the background task ends only when the host stops. **`ready()` is true once
every issuer has been fetched once, and stays true.** A later outage at an issuer stops new sign-ins from that
issuer and nothing else: sessions do not depend on the issuer. Until the first fetch succeeds the host is not ready,
so the platform sends it no traffic.

- The key set is kept for the answer's `max-age`, held between 5 minutes and 24 hours, 1 hour if none is given, and
  fetched again in the background when it lapses; a failed fetch keeps the old set.
- The discovery document is fetched again daily. When the endpoints it names change, the change is taken up and
  audited (`issuer_endpoints` with the old and new values). **A failed rediscovery does not stop key refresh**: the
  key set is fetched from the endpoints already held.
- **A sign-in never waits on a background fetch.** Fetches run outside the lock that guards the held set, one at a
  time per issuer, and the lock is taken only to swap the set in. The one exception is the refetch for an unknown
  `kid`, which that sign-in waits for, bounded by the 10-second time-out.
- A token whose `kid` is not in the set causes one fetch of the set, at most once every 5 minutes per issuer. So
  an issuer's key rotation is taken up at the first sign-in that uses the new key, and a stream of made-up `kid`s
  causes at most one fetch per 5 minutes.
- A key that leaves the issuer's set is gone at the next fetch. Sessions do not depend on keys: a token is verified
  once, at sign-in.

### 3.6 The subject, and the email

- **The subject is the pair `(iss, sub)`.** OpenID Connect names those two together as the only stable identifier
  ([OIDC Core 5.7](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability)). Stored as one string it
  is `oidc:` + the percent-encoded issuer + `:` + the percent-encoded subject, with nothing left unencoded but
  letters, digits and `-._~`, so the separator cannot occur inside either part. That string is the `subject` and the
  `user_id` the host gives the invited door (SD-034 5.4). It is never signed into the database: the signed person is
  the permanent id this host's invited door mints, `invited:` and 32 lower-case hexadecimal characters. **Proposed
  (connected host only, SD-040):** tying `invited:` to the `outside` signer prefix (SD-040 3.3 and 3.5) applies only
  to the two-host connected deployment.
- **Some issuers give a subject per application.** Microsoft's ID tokens say `sub` "is unique to a particular
  application ID" ([ID token claims](https://learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference)).
  So a new client registration at such an issuer gives every person a new pair. The client id is therefore part of
  the registration the operator keeps, and changing it is changing the issuer. **The operator guide says this where
  it describes registering an issuer**: after the change, a person whose token states a verified email is merged
  back into their earlier self at their next sign-in, and a person whose token does not is a new person who must be
  invited again or linked by an operator, which on an issuer that never states it is everyone (3.2, 3.10). The
  start check of 3.2 stops the change happening by mistake. The real-issuer run checks which claim is stable, by signing one person in
  through two registrations (section 6, run A). This design does not read a tenant-wide id (for example `oid`) in
  place of `sub`; offboarding at the identity provider (a later request) may store one beside the admission.
- **Comparing addresses.** Batten compares two addresses in one way, for the invitation match and for the merge
  alike: an address made only of ASCII characters is compared after folding the letters `A` to `Z` to lower case,
  and nothing else is changed. An address with any other character, in the local part or the domain, is never
  folded: it matches an invitation only when it is the same code point for code point, and it is never looked up
  for a merge, so it never merges. Full Unicode lower-casing is not used because it maps other characters onto
  ASCII letters (the Kelvin sign, U+212A, lower-cases to `k`), which would merge a different mailbox into the
  person holding the ASCII address. A domain in Unicode form is not converted to its ASCII form either: the
  standard library's IDNA codec applies the older mapping, which folds the Kelvin sign too, so a Unicode domain and
  its `xn--` form are two addresses here. Forms that a provider delivers to one mailbox but batten sees as two
  (dots or `+tags` in the local part at some providers, a Unicode domain and its ASCII form) therefore never merge.
  That direction is safe, and the rule is not to be replaced by a normaliser. **This rule replaces SD-034 5.2's
  lower-casing of the whole address on every host**, because one function serves the invitation match on the
  Databricks, local and container hosts alike: the builders change `_address` in the shared invitations code
  (`batten/invitations/_values.py`) itself, to fold `A` to `Z` only when every character is ASCII and otherwise to
  match exactly, and never to use such an address for a merge lookup. Addresses are stored exactly as given, and
  both sides are folded by that function at comparison, never in storage; main stores the folded value today, so
  rows written before the change may hold a full-Unicode fold that cannot be undone, which the change's migration
  notes (no person outside a workspace has been invited before it). The merge looks up the holder by a fold key
  computed in Python by the same function and stored beside the address, never by PostgreSQL's `lower()`, whose
  case mapping is not this rule.
- **What is not an address.** An email that contains a control character (NUL among them) or is longer than 254
  characters is treated as no email: the verifier gives `email` none and `email_verified` false, so no join fails
  at the store instead of refusing.
- **The email** is read only when the registration's `email` allows (3.2), only into `SignedIn.email`, and only the
  invited door reads it, at joining: to compare with the invitation's address (by the rule above), to store
  with the admission, and to find an earlier person with the same address, for the merge of 3.10. The merge is the
  one place a person is found by email, and only for a sign-in identity batten has not seen before.
  The gate, the other doors and the session never key on it, and no later sign-in finds a person by it. A test
  checks that no other code reads it.

### 3.7 Which issuers may hold which roles

Each registered issuer lists the roles its subjects may hold. The doors apply it:

- **At joining**, an invitation whose role the person's issuer may not hold is refused, `issuer_role`, before
  anything is written.
- **At every check**, a person's roles are their admissions' roles cut down to their issuer's roles. A role taken
  away from an issuer by the operator is gone at the next call, as a removal is.
- **At start**, the issuers' roles must be roles the release declares. **Proposed (connected host only, SD-040):**
  requiring those roles to stay within the `outside` signer's roles (SD-040 3.3) applies only to the two-host
  connected deployment.

So an application that invites a customer into a staff role, by mistake or by a flaw in its own rules, admits
nobody. **Proposed (connected host only, SD-040):** that the database accepts a host's signature only for its own
issuers' subjects is SD-040's proposal.

### 3.8 Sign-out, removal, streams and agent turns

| Event | What ends it | When |
| --- | --- | --- |
| Sign-out | `still_signed_in` is false; encrypted renewal key deleted | The next call; an open stream at its next event or 15-second heartbeat; an agent turn at its next gate |
| Idle or absolute expiry | The same; encrypted renewal key deleted | The same |
| Removal of the person's admission, or revocation (SD-034 5.7) | `still_admitted` is false; the session stays and admits nothing | The next call on every instance (on the connected two-host deployment: **proposed (connected host only, SD-040)** through SD-040 3.6's removal read folded with `identify`) |
| The operator ends the person (`person-end`, below) | Every session and every admission of the person; every encrypted renewal key deleted | The same |
| An issuer removed from `access.signIn` | Every session of it is `issuer_unknown` | The next start |
| The person deleted at the identity provider | Nothing in batten | The session's own expiry (or next token renewal failure). The offboarding runbook runs `person-end` first |

**Ending one person.** One audited operator command, `person-end <issuer id> <subject>`, run as the other operator
commands are (ADR-025): in one transaction it ends every live session of every pair bound to the person that pair
resolves to (`ended_reason = 'operator'`) and deletes their encrypted renewal keys, sets `removed_at` on every live admission of that person, deletes the person's allow rows in the grant record
(SD-042) and keeps their exclusions, clears the person's current address (3.10) by inserting a row with no
address, sets the person's ended mark (3.10), inserts a row in `identity_removals` (**proposed (connected host only,
SD-040)** for cross-host removal propagation, SD-040 3.6), and writes the required audit row `identity:ended` with the counts. It prints the counts and changes nothing
if the pair is unknown. The operator guide's offboarding runbook for this host is:

1. Run `person-end` for the person's issuer and subject (shown in the audit of their admission), and check that it
   ended at least one admission.
2. Then delete or disable the person at the identity provider.
3. Nothing more for a person who signed in under several pairs (3.10): `person-end` ends the person, whichever of
   their pairs it is given. A person ended this way holds no current address and is never merged into again, so a
   new holder of their address (a mailbox or domain given to someone else) does not become them: invited, that
   holder is a new person. If the same human returns under a new pair, the operator may link them with
   `person-link`, which is audited, and only on what the audit (the earlier id's `identity:admitted` and
   `identity:merged` rows) and the issuer's records show, never on the person's word about the address.

The same question at the same places, so no new path: the agent policy and the stream authenticator ask
`still_admitted` today, and on this host that asks `still_signed_in` first. A refused stream closes with no error
frame and an agent turn ends with `policy_denied`, as for group removal.

### 3.9 CSRF and origin

- The session cookie is `SameSite=Lax`: a cross-site `POST`, `fetch` or form carries no cookie.
- The gate's existing rule stays: every method but `GET` and `HEAD` needs `Origin` exactly the host's origin; a
  request with no `Origin` is refused. That covers sign-out and the join route.
- `GET` and `HEAD` must not change anything. Operations already keep to that (CONTRACT-001); the sign-in start
  writes only an attempt, which is harmless, and the callback is bound to the attempt cookie by `state`.
- The host header must be the configured host, as on the Databricks host.

### 3.10 Invitations over this sign-in

SD-034's invitation, link and door are unchanged; this is its slice 5b, "the invited door on a host outside Apps".

1. The link is `<origin>/_batten/join#<id>.<secret>`. The join page is static and served to anybody; it reads the
   fragment into the tab's `sessionStorage` and drops it from the address bar.
2. With no session, the page goes to the entry, `/_batten/sign-in/?return=/_batten/join`, so it needs no issuer id
   and the one-or-many rule stays in one place. The person signs up or signs in
   at the issuer and comes back in the same tab, and the page takes the fragment from `sessionStorage`. **SD-034's
   open question, whether the fragment survives a first sign-in, falls away here**: batten owns the redirect. If the
   person finishes in another tab, the page asks them to open the link again, as SD-034 2.3 already does.
3. The page posts to the join route, which runs SD-034 5.2 with `Person(subject, user_id, email)` from `SignedIn`.
   For an invitation with an address, the issuer's verified email must equal it. The admission is then held by the
   person's permanent id, and the pair is bound to that id: a later sign-in by the same pair finds the person by the
   pair, never by email. Only a pair batten has not seen before is looked up by its email, for the merge below.

**Who invites, and shared links.** Invitations are created by authorized operations and redeemed here. **Proposed
(connected host only, SD-040):** the two-host split where a staff person on the Databricks App invites a client's main
contact and an invitation written from the outside host must be to a role and scope kind marked `outside: true`,
rechecked by `joined` (SD-040 3.5), applies only to the connected two-host deployment. The door takes the role and
scope from the invitation, and the issuer-per-role rule (3.7) applies on top. A **shared link** carries no address, so there is nothing for the email to equal. What
the host requires instead is what the owner decided for SD-034's question 4 and SD-034 5.11 records: nobody is
admitted without a verified email. So for a shared link the email is checked against the issuer's verification
only (3.2, 3.6): a sign-in with no verified email cannot redeem it, `email_unverified`. The verified email is stored
with every admission, shared or not (a new `email` column of `invitation_admissions`, slice 5a), so the merge
below covers people who joined by a shared link too. SD-035 does not decide this; it holds only
that the signed subject is never an address.

A person signed in with no admission passes no gate: every call is the uniform `403` with `not_invited` in the
audit, the same refusal as anybody else.

**A known verified email under a new pair is the same person (the owner's decision, section 9).** When a pair
batten has not seen before signs in, and its email is one an earlier person holds, batten merges it into that person.

*When a merge happens.* At the first admitted check or join of a pair that is bound to nobody, the door looks for
the person whose **current address** is its email, compared by the rule of 3.6, so an address with a character
outside ASCII is never looked up. A person's current address lives in one table, `identity_addresses` (**proposed
(connected host only, SD-040)** for SD-040 3.9's two-host grants), which is append-only: the newest row for an
application and person is the current address, and a newest row with no address means the person has none and is found
by nobody. Every row carries the login that wrote it and the time, both filled by the database and not insertable.
The runtime role may only insert, and only for an `invited:` id that has no ended mark; nobody updates or deletes;
the operator's commands write by inserting too. **An address
is written into `identity_addresses` only from an email the token states as verified** (`email_verified` as the
JSON boolean `true`), so the holder a merge lands on was proven by a token exactly as the arriving pair is; the
`"issuer"` setting (3.2) counts for redeeming invitations and for nothing here. The door inserts a row with the
person's first admission, with the address if the email is stated as verified and with no address if it is not,
and again in its transaction at each admitted sign-in of any of their pairs:

- whose email is stated as verified and differs from the current address: a row with the new address. Having no
  current address counts as differing;
- whose email differs from the current address but is not stated as verified: **the old address stays current**.
  A new email that is not stated as verified never replaces or clears it.

The door skips the address insert for an ended person.

Older addresses stay with the admissions, in the table's older rows and in the audit, and are never looked up, so
an address a person has left behind, which may lapse and be given to someone else, does not lead to them. **The
merge reads only `identity_addresses`, never the addresses in link or admission rows**; so the operator-only mark on
those rows that SD-040 proposed is not needed, since marking them changes nothing about the merge.

**The ended mark** is the operator's alone: `person-end` sets it, under the operator's login, once for a person, and
the outside role can read it but neither write nor clear it. An ended person holds no current address (`person-end`
clears it), the outside role cannot give them one, and **the lookup query itself excludes every person with an
ended mark**, not only those whose newest row is empty. That covers a door insert that passed the insert policy
while a concurrent `person-end` had not yet committed, which can leave an address as the newest row of an ended
person; the test table has that interleaving. The door decides from
the email and `email_verified` the session row took from this sign-in's token (3.4), and from nothing else. It
merges only when all of these hold:

- the ID token said `email_verified` as the JSON boolean `true` at this sign-in (a string `"true"` is not). An email the issuer did not state it verified does not
  merge, even under the registration's `"issuer"` setting (3.2), until the owner answers the question of section 9;
  if a person already holds it, the pair is refused `merge_unverified` and no new person is made for it either;
- exactly one person holds the address. If more than one does, the pair is refused `merge_ambiguous`, and the
  operator settles it with `person-end` of the holder who should not have it or with `person-link`;
- the pair is bound to nobody. A pair is bound once, to one person, and is never moved by a later email: a person
  whose address changes at the issuer keeps their binding, and a pair cannot be pointed at another person by
  changing its email;
- the registration reads the issuer's email (`email` is not `"never"`).

It is done in one transaction under the application's join lock (SD-034 5.11), taken before the holder is looked
up, so two new pairs with one address cannot each make a person. `person-link` takes the same lock, so a link and a merge of one address cannot
interleave.

*A merge across issuers.* With two issuers registered, the merge joins a pair from either to a person who came
through the other, as the owner's question intended. So every person is only as safe as the weakest registered
issuer: anyone that issuer gives a verified copy of a person's address becomes that person. 3.7 still cuts the roles
to those the weaker issuer may hold, which limits the scopes, but not the person's history and rows under the
permanent id, which the merged pair now reads. Issuers differ here in ways their documentation states: for example,
Google
([verifying an ID token](https://developers.google.com/identity/gsi/web/guides/verify-google-id-token)) documents that it is not authoritative for an address outside its own mail service unless the token carries
`hd`. **The operator guide says, where it describes registering an issuer**: registering a second issuer extends the
merge to it; register only issuers whose verification you would accept for every person. With one issuer, as in the
first release, nothing more is needed. If a second issuer is ever added, restricting the merge to pairs from the
same issuer is the cheaper guard, since the motivating cases (a recreated account, a changed client registration)
stay within one issuer; that is the owner's decision then.

*What it writes.* A row in `identity_links` binding the pair, with its verified email, to the earlier permanent id,
and the required audit row `identity:merged`: the permanent id, the pair's issuer id and subject, and the pair it
was found through. The address itself is not in the audit row. Nothing else is written. **Nothing moves**: the new
pair never had a permanent id of its own, so no admission, grant, exclusion or application row was ever written for
it. The grants and exclusions SD-042 5 moves at a link have nothing to move here.

*What each side sees.* The person signs in and is their earlier self at once, with every live admission, grant and
row they had; their roles are still cut to what the new pair's issuer may hold (3.7). A person whose admissions
were all removed, without `person-end`, is merged as the same id with nothing live, and needs a new invitation. An
ended person is never merged into, because they hold no current address: a new pair with their old address is a new
person on its own invitation, as any first join is. If it is the same human, the operator may link them back (3.8),
and they get back nothing they held, grants included, because `person-end` deleted the person's allow rows in the
grant record. A person linked back keeps their ended mark, so they are never found by email again; they sign in
under their bound pairs and are admitted by new invitations. The operator sees the audit row.
The permanent id the application holds for the person never changes, so it has nothing to carry over, and the
`linked` step below is not started at a merge.

**Two permanent ids for one human: `person-link`.** The merge prevents a second id only when the email matches,
so a case is left for the operator. A person can still end up with two accounts: invited at two addresses and
signed in under a pair for each, or back after losing their address with a new pair and a new address. For these
the operator runs the audited command `person-link <earlier permanent id> <issuer id> <subject>`, naming the pair
of the newer account. That pair is in the `identity:admitted` audit row of the newer account, or, for a pair never
admitted, in the `not_invited` audit row of its refused calls; both carry the issuer id and subject, never the
address. The operator links only on what the audit and the issuer's records show about the earlier id, never on
the person's word. In one transaction it writes:

- a row in `identity_links` binding the pair, with its verified email, to the earlier id. If the pair already holds
  a permanent id of its own (the newer id), every pair bound to the newer id is bound to the earlier id, so nobody
  is signed as the newer id again;
- `removed_at` on each live admission of the newer id, and an admission for the earlier id with the same
  invitation, role and scope. A moved admission is not another use of a capped invitation, and one the earlier id
  already holds is not duplicated;
- every row of the grant record naming the newer id, allows and exclusions alike, rewritten to the earlier id (SD-042
  5, with the owner's answer there that grants move as well as exclusions);
- a row in `identity_removals` for each scope touched (on the connected two-host deployment: **proposed (connected
  host only, SD-040)**, SD-040 3.6), so all instances drop the newer id's admissions at the next call;
- a row in `identity_addresses` with no address for the newer id, which no longer leads to anyone; the earlier id's
  current address is left as it is;
- the required audit row `identity:linked`, with both ids and the counts of admissions and grant rows moved.

It is refused for an earlier id that is unknown or the same as the newer one, and for a pair whose verified email
a third person holds, which it checks under the join lock. Running it again for a pair already bound to that earlier id writes nothing and only starts
again what the first run started. After the transaction commits, it starts `joined` once for each admission it
inserted, with the admission's id as its one parameter, as the invited door does after a join (**proposed (connected
host only, SD-040)** for SD-040 3.5's two-host rule), and then
the release's `linked` step once, if the release declares one and a newer id existed. It starts both with the
operator's own credential, in the operator profile (ADR-025). The serving host starts nothing new, so the rule
that it starts no job but `joined`, and that only for admissions its door has just written, is unchanged. If a
start fails, the command says so and exits non-zero.

**The `linked` step.** An optional release operation, declared as `linked` beside `joined` in the invitations
declaration and checked as `joined` is: a mutation that declares no resource and that a batch actor may run. It is
the simplest form that lets an application carry a person's work over. **It has a consumer**: an application whose
owner decided that, when one person ends up with two accounts, their work moves to the first account. **It is
wanted before client people are invited**, so its slice (5c) comes before the invited door is opened to them. What
was asked of it, and what this record gives:

1. **The two permanent ids, as asked**: `earlier`, the person linked to, and `newer`, the id the pair held. After a
   link the caller's id is the earlier one, so the step is the only place the application learns the newer id. It is
   **not started at the automatic merge**, which is the one difference from what was asked: a merge never mints a
   newer id (above), so the application has no rows under one and nothing to move.
2. **`scopes`, as asked**: one entry per moved admission, with `role`, `scope_kind` and `scope_id` as the release
   declared the scope. The scope id is the application's own id for the scope, so where its client roles are scoped
   to an account, it is the account id; batten knows no other notion of an account. Because the step runs as the
   batch identity, the application can also list from its own rows the accounts where `newer` holds a role, which
   covers a role that did not come from an admission.
3. **As the batch identity, as asked**: it is a job of the release, started by the operator command as `joined` is.
   **Proposed (connected host only, SD-040):** running it on the staff host and signing it as the batch identity on
   the staff side (SD-040 3.4) applies only to the two-host connected deployment.
   Batten starts it once per link and does not retry it. A rerun of `person-link` starts it again, so the handler is
   idempotent per pair of ids; an application that declares it must make it so.
4. **A refusal inside the handler is not a failed link, as asked**: the handler's result, whatever it says, is
   recorded in the audit row `identity:linked_step`. Only a failed start or a raised error is a failure of the step,
   and that is reported by the command's exit and in the same audit row.

*If the step fails, or the staff host is not running.* The link is committed before anything is started, and
nothing the step does undoes it. The person signs in as the earlier id at once, with the moved admissions and
grants. What waits is only the application's own rows under the newer id, which the person does not see until the
step has run; the operator runs `person-link` again once the staff host is up. The automatic merge starts nothing,
so no sign-in ever waits on an application's handler or on the staff host. An application that does not declare
`linked` is not told of a link, and its rows under the newer id are left behind; the operator guide says so.

Neither the merge nor the link is undone by the host's login. **Proposed (connected host only, SD-040):** the
two-host grants for `identity_links` (the outside role inserts bindings at a merge; the operator writes and rebinds
them at a link; nobody deletes them), for `identity_addresses` and the ended mark, and for the admissions' `email`
column are SD-040 3.9's proposal.

**Proposed (connected host only, SD-040): a connected container host that has been taken over** can, until it is
rebuilt, insert a current address for any live `invited:` person, and so claim that person for a later merge by an
address the attacker has verified. That is a known limit, recorded in SD-040 4.1 with its recovery step: the
operator clears, by inserting a row with no address, every current address whose newest row the container host's login
wrote inside the window. Those people miss one automatic merge and set their address again at their next verified
sign-in. No further mechanism is added for that attacker.

**SD-034's owner questions in this form:**

| SD-034 question | Here |
| --- | --- |
| 5. A known verified email arriving with a new user id | **Decided by the owner, 2026-12-25: merge automatically on the verified email.** Recorded in section 9 of this record; it closes SD-034's question 5 too |
| 6. A one-time confirmation link for shared links | **Falls away.** Every person who redeems an invitation, shared or not, has an email the issuer verified, or they cannot redeem. Batten sends no confirmation link. Where the issuer gives no `email_verified` claim, turning on `"issuer"` for it (the owner's decision, 3.2) is the same trust for shared links as for addressed ones. Whether that trust also merges is the open question of section 9 |
| A cap on open invitations per resource | **Still applies**, unchanged by sign-in. It belongs to SD-034's slice 4 ceilings; recommended there as an operator ceiling `maxOpen` per scope beside `maxUses` |
| Roles that need extra fields at joining | **Still applies**, unchanged by sign-in. The join page that asks for them is not built (ROADMAP); it is the same page on every host |
| 7. Trusting a platform-forwarded email | **Falls away** on this host. It is replaced by the per-issuer `email` setting (3.2) |
| Merging across doors (5.11, slice 4b) | **Not needed when only invitations are used.** Where a host without Databricks admits people via both groups/roster and invitations, cross-door merging remains outside this record |

## 4. Dependencies and the host lock

**No new distribution.** The verifier needs RSA with SHA-256 and big-integer key loading, which `cryptography` has.
The HTTP calls use the standard library.

| Lock | Change | Why |
| --- | --- | --- |
| The host without Databricks lock (SD-047) | `batten-local`'s `sign-in` extra names `cryptography` and `certifi` as direct requirements, and the Databricks-free container lock includes it with no `databricks-sdk` | So the verifier's library and its trust roots are in the lock deliberately without pulling in Databricks libraries |
| **Proposed (connected host only, SD-038):** `databricks-container` (ADR-026) | The same `sign-in` extra included in SD-038's connected-host lock (already in the Apps closure via `google-auth` and `requests`) | Applies only if the connected container host is adopted |
| `databricks-apps` | None. The Databricks host does not load the sign-in extra | — |
| `local` | None. The local host keeps its fixture people; the sign-in is tested in the development environment | — |

The package `batten.hosting.signin` imports both, so it cannot be imported from an install of the `local` lock
alone; nothing on the local host imports it. None of the lock files, `scripts/host_locks.py` or the digest tables
change in this design.

**Decided: no JOSE library.** PyJWT 2.15.1 (one pure-Python wheel of 34 KB, using `cryptography`) would add one
distribution to the container lock. It handles many algorithms and key formats this design refuses, so it adds
code to review and none that is needed. The hand-written path is judged by its tests: algorithm confusion (`alg`
`none`, a symmetric algorithm keyed with the public key, an unknown key id, a key in the header) is covered in
section 5, and slice 2 gets a security review of its own.

## 5. Testing with no network

A **test issuer** in `tests/support/`: an RSA key pair made per test session, a discovery document, a key set and
a token endpoint, served by an in-process ASGI app through an injected transport, so no test opens a socket. It
issues tokens on request with any claim, header or key, which is what the refusals need.

Every refusal is a test:

| Case | Expected |
| --- | --- |
| A token with one byte of its payload or signature changed | `token_signature` |
| `alg` `none` with an empty signature; `HS256` keyed with the issuer's public key in PEM and in JWK form; `RS384`; `alg` in lower case; a `jwk`, `jku`, `x5u` or `x5c` header naming the attacker's key | `token_alg` |
| A `kid` not in the set; then the same after the 5-minute window, with the key added | Refused once, at most one fetch; then accepted |
| `exp` 61 seconds past; `nbf` 61 seconds ahead; `iat` 11 minutes old | `token_expired`, `token_not_yet`, `token_expired` |
| `aud` another client; a list without the client; a list with it and `azp` another; a list of the client and an audience batten does not trust | `token_audience` |
| A `crit` header | `token_alg` |
| The token's `kid` names a key with `use: enc`, or with `alg: RS384` | `token_signature`, the key being left out of the set |
| A key set with two keys of one `kid` | The set is refused; the sign-in fails with `issuer_keys` |
| A discovery document naming an `http` endpoint; any of the three calls answered with a redirect | Refused; nothing is followed |
| A callback at another issuer's path; an `iss` parameter unlike the issuer where discovery advertises it | `attempt_unknown`, `issuer_mixup` |
| A new sign-in in a browser holding a live session | The old row is ended, `replaced` |
| A start with a `clientId` unlike the recorded one; after `sign-in-client` | Refused, naming both; then starts |
| A roster in the environment of the connected container host (**proposed (connected host only, SD-038/SD-040)**) | Start refused |
| Groups reported by sign-in; issuer reporting no groups with invitation or roster | Roles mapped from sign-in groups; fallback to invitation or operator's list |
| Renewal enabled: token stored encrypted; key not in DB; renewal disabled | Ciphertext in `sign_in_sessions`, never plaintext, never in `SignedIn` or audit/logs; `offline_access` omitted and tokens dropped when disabled |
| Renewal enabled: sign-out, expiry, replacement, 21st-session eviction, `person-end` | Encrypted renewal key deleted (`NULL`) immediately, never kept for the 30-day sweep window |
| A `GET` with no session preferring `text/html`; the same preferring JSON | `303` to `/_batten/sign-in/` with the path as `return`; the uniform `403` |
| The entry with one issuer; with two | `303` to that issuer's start; a page with one link per issuer |
| A new pair with `email_verified: true` and an address an earlier person holds, with no invitation | Merged: signs in as the earlier permanent id with every live admission and can read its scopes; `identity_links` row and `identity:merged` audit row without the address; no new id is minted |
| The same with the address in another case of ASCII letters | Merged |
| An address an earlier person holds in ASCII, arriving with the Kelvin sign (U+212A) for `k` in the local part; with the dotted capital I (U+0130) for `i` in the domain | Not merged, never looked up; an addressed invitation to the ASCII address refuses it as a mismatch |
| The same address with dots or a `+tag` added in the local part; with the domain in its `xn--` form against its Unicode form | Not merged; two addresses |
| The same with `email_verified` false or absent, under `"claim"` and under `"issuer"` | `merge_unverified`; no new person |
| A first admission under `"issuer"` with an email the token does not state as verified | A row with no address: no current address |
| A new pair with `email_verified: true` whose address was earlier held only by a person whose email was never stated as verified | A new person on its own invitation; not merged |
| A door's address insert for a person whose `person-end` commits after the insert passed the policy; then a new pair with that address | The lookup skips the ended person: a new person on its own invitation |
| An address two people hold | `merge_ambiguous` |
| A bound pair whose email changes to another person's address | Still the first person; no merge |
| Two new pairs with one new address joining at once | One person, one merge |
| A merged pair from an issuer that may not hold a role the person holds | That role is cut (3.7) |
| A person ended with `person-end`, then a new pair with the same address and its own invitation; with no invitation | A new person with a new id; `not_invited` |
| An ended person, then an insert into `identity_addresses` for them by the outside role; a write of the ended mark by the outside role; a second `person-end` | Refused; refused; the mark is unchanged |
| A person whose new email does not count as verified at a later sign-in | The old address stays current |
| An update or delete of an `identity_addresses` row by any role; an insert naming `login` or `set_at` | Refused |
| `person-link` of a newer id | The newer id's current address is cleared; the earlier id's is unchanged |
| The same human then linked to the ended id with `person-link` | The same id, admitted to nothing, never merged into; their earlier allow rows are gone and an exclusion still applies; invited to one scope, they reach only that scope |
| A person whose current address changed at a later sign-in; a new pair with the earlier address | Not merged: only the current address is looked up |
| `email_verified` as the string `"true"`, as `1`, as `null` | Not stated verified |
| An email with a NUL or another control character; one of 255 characters | No email |
| `person-link` and a merge of one address at once | One waits for the other's lock; the refusal for a third person's address holds |
| `person-link` for a never-admitted pair with a new address | Bound to the earlier id; `linked` not started |
| `person-link` for the pair of a newer admitted id | Signs in as the earlier id; the newer id's admissions dropped on both hosts with an `identity_removals` row per scope; `joined` runs for each inserted admission and the earlier id can read the scope; a capped invitation is not counted used again; a held admission is not duplicated; the newer id's grant rows, allows and exclusions, name the earlier id |
| The same with `linked` declared; undeclared; the handler returning a refusal; the handler raising; the start failing, then a rerun | `linked` gets `earlier`, `newer` and the moved scopes; not started; recorded, the link stands; recorded as failed, the link stands; non-zero exit, the rerun starts it again and writes nothing else |
| `person-link` for an address a third person holds; for the earlier id itself | Refused |
| The entry with two issuers and `return` holding `"><script>` | The page's links carry `return=%2F` (the rule failed); no markup from the request appears in the page |
| A key set or discovery document 60,000 `[` deep; with duplicate members; with `NaN` | A failed fetch with backoff; the background task keeps running |
| A failed fetch whose answer body holds a marker string | The audit row has the reason and status only; the marker appears in no audit row or log |
| An `exp` of 400 digits; a `nonce` or `email` holding a lone surrogate | `token_claims`; `token_malformed` |
| Real key pairs with `e=3`, an even exponent, a 9000-bit modulus; an `n` of one character | Each key left out of the set; the other keys kept |
| A signature with non-canonical base64url padding bits | `token_malformed` |
| A slow refresh in flight while a sign-in's key is held | The sign-in does not wait |
| Discovery answering `503` past its daily refetch while keys answer | Keys still refreshed from the held endpoints |
| Rediscovery naming new endpoints | Taken up and audited |
| `HTTPS_PROXY` set; the issuer in `NO_PROXY` | Calls tunnel through the proxy; calls go direct |
| `person-end` with a stream open on another instance | Every session and admission ended; the stream ends at its next heartbeat |
| No issuer reachable at start; then reachable; then unreachable again | Not ready; ready; still ready, new sign-ins refused, existing sessions served |
| The App's login inserting a session row (**proposed (connected host only, SD-040)**) | Refused by the grants |
| `iss` with a trailing `/` | `token_issuer` |
| Another nonce; a replayed callback; `state` not the cookie's | `token_nonce`, `attempt_unknown`, `state_mismatch` |
| A 1024-bit key | `token_signature` |
| `X-Forwarded-Email`, `X-Forwarded-User` and `X-Forwarded-Access-Token` of a roster person, with no session | `no_session`; the gate never reads them, and an application route behind it does not receive them |
| The same headers with another person's session | The session's person, never the header's |
| A forged, truncated or other application's session cookie | `no_session` or `malformed` |
| Sign-out, then the old cookie on another instance | `session_ended` |
| Sign-out with a stream open; with an agent turn running | Stream closes at the next heartbeat; turn ends at its next gate |
| A `POST` with no `Origin`, or another origin | `origin` |
| `return=//elsewhere`, `return=https://elsewhere`, `return=/\elsewhere`; `return=/a/b` | Redirect to `/`; to `/a/b` |
| An invitation to a role the issuer may not hold | `issuer_role` |
| A verified email unlike the invitation's | `email_mismatch` |
| `email_verified` false or absent with `email: "claim"`, for an addressed invitation and for a shared link; the same with `email: "issuer"` | `email_unverified`; admitted |

A browser test on the local cluster (nightly, as `bun run test:native`) runs the whole flow in Chromium against the
test issuer run as a local process with a sign-in page: sign-in, a call, joining by invitation across the sign-in,
sign-out, and the old cookie refused.

## 6. What only a real issuer can prove

**Run A, the claims, as early as possible.** It needs no batten code, only a throwaway client registration in a
new external-customer tenant (or a test tenant that already exists) and any standard OIDC client run by hand
against it with PKCE. It reads the discovery document and one ID token for a person who signed up with the emailed
passcode, and records:

1. **Which email claims the issuer sends**, for a person who signs up with an emailed code and for a personal
   Microsoft account: whether `email` is present with the `email` scope, and whether `email_verified` is. A test
   tenant already showed `email` without `email_verified` for the first kind (3.2).
2. The discovery document's `issuer` equals the token's `iss`, byte for byte, every endpoint is `https`, and
   **every key in the key set has a `kid`** (keys without one are not supported, 3.5).
3. Whether discovery advertises `authorization_response_iss_parameter_supported`.
4. **Which claim stays the same for one person across two client registrations**: register two clients and sign
   one person in through both. If `sub` differs and only a tenant-wide claim agrees, the operator guide says so,
   and whether to key on that claim is decided then.
5. The `sub` across a deletion and re-registration with the same address (expected: a new `sub`, which section 9
   governs).

**Run B, through the host**, once on the host without Databricks with the same tenant:

6. An invited person creating their account with the emailed passcode and coming back to the join page in the
   same tab.
7. Sign-out through `end_session_endpoint` with no `id_token_hint`: whether the person is signed out at the issuer
   without a prompt, and returned.
8. The time from sign-in to first call through the container platform and its edge, warm, and **the time of an
   ordinary call, warm**, with the session and admission reads over the network to PostgreSQL.
9. With renewal enabled, a session continuing past one hour (renewed using the encrypted renewal key), and verifying
   that sign-out deletes the renewal key.

Key rotation by the issuer cannot be forced; it is covered by the test issuer only.

## 7. Slices

Working days for one engineer, including tests and review rounds. None starts before this record is accepted.

| # | Slice | Needs | Days |
| --- | --- | --- | --- |
| 0 | This record | — | 1 |
| A | Run A of section 6, the claims: no batten code; the findings go into this record | a tenant, the owner's approval for a new one | 0.5 |
| 1 | The `IdentitySource` seam (3.1) on the host without Databricks (independent of SD-038) | — | 1.5 |
| 2 | The verifier, the key cache and discovery, readiness, the three calls (TLS default, no redirects, `https` only), and the test issuer, with every token refusal of section 5, algorithm confusion first; its own security review | — | 3 |
| 3 | `sign_in_attempts`, `sign_in_sessions` (including optional encrypted renewal key column, cleared on end) and `sign_in_issuers`: the stores migration, the grants, the store port, an in-memory store, the PostgreSQL store, the set-once rule, the sweep, and a conformance suite | — | 2 |
| 4 | `OidcSignIn`: the entry route and `sign_in`, the routes with a callback per issuer, PKCE, `state` and `nonce`, the return path rule, the cookies, a new sign-in ending the old row, the code exchange with the secret from CONTRACT-028, opt-in encrypted renewal key (with encryption key outside PostgreSQL) and deletion on session end, groups from sign-in with fallback to invitations or roster, `access.signIn` and its start checks (`clientId` against the record, and `sign-in-client`), the per-issuer `email` setting with `"issuer"`, `ready`, forged headers ignored; contract text in CONTRACT-001, CONTRACT-004 and CONTRACT-017, and the operator guide's page on registering an issuer, with the warning of 3.6 | 1, 2, 3, host without Databricks (SD-047) | 6.5 |
| 5 | Issuer per role, and the invited door over this sign-in (SD-034 slice 5b): `Person` from `SignedIn`, `issuer_role`, the join page across the sign-in | 4 | 3 |
| 5a | The verified email stored with every admission, `email_unverified` for a shared link, the merge on the verified email with its refusals, and `person-link` for a pair never admitted | 5 | 2 |
| 5c | `person-link` for a newer id: the admissions moved with `joined` started for each, the grant record's rows rewritten (SD-042 5), and the optional `linked` step declared, checked and started; contract text in CONTRACT-001 | 5a, SD-042's grant record | 2 |
| 6 | Streams and agent turns end at sign-out and expiry; `person-end` (also deleting renewal keys) and the offboarding runbook; the tests of 3.8. **Proposed (connected host only, SD-040):** folding the session read with SD-040's removal and digest reads | 4 | 2.5 |
| 7 | The browser test on the local cluster with the test issuer as a process | 4, 5 | 2 |
| 8 | Run B of section 6 (including renewal past one hour), then this record and the guide updated with its findings | 5, host without Databricks (SD-047), the tenant of run A | 1 |

| Total | Days | With 20 percent |
| --- | --- | --- |
| Slices 0, A and 1 to 8 | 27 | 32.5 |
| Of which the invited door (slices 5, 5a and 5c), which is G1 on this issuer | 7 | 8.5 |

The `"issuer"` email setting is counted in slice 4 (half a day), since the first deployment's issuer is expected
to need it.

Slices A, 1, 2 and 3 need no answer from the owner and no Databricks host. Slice 4 and everything after it builds on
the host without Databricks (SD-047). **Proposed (connected host only, SD-038/SD-040):** wiring this source onto the
Databricks-connected container host (SD-038) and folding two-host removal/digest reads and grants (SD-040) is step 5
of SD-047.

**Migrations.** Slice 3 adds a migration to the stores component `identity` (if SD-040's proposed slice 3 also adds
one later, whichever merges first takes the next number; the other renumbers on rebase).

**Not included:** Databricks-connected host integration (SD-038/SD-040, proposed); Databricks token exchange (section
1); invited people with UMF tables on Databricks (SD-034 slice 8); merging across doors (SD-034 slice 4b);
offboarding at the identity provider; self-registration.

## 8. Acceptance

- A tampered token, an expired token, a token for another audience and a forged identity header are each refused,
  and the audit says why. (Section 5.)
- Signing out ends the session and deletes any encrypted renewal key: the old cookie is refused at the next call on
  any instance, an open stream ends within one heartbeat, and an agent turn at its next gate.
- When renewal is enabled, the renewal key is stored encrypted in PostgreSQL with its encryption key outside the
  database, never exposed to the application or logged, and deleted on sign-out, expiry, replacement, eviction, or
  `person-end`. When disabled, `offline_access` is omitted and tokens are dropped.
- An invited person signs up or in at the registered issuer, redeems the invitation with a matching verified email,
  and holds only the invited role on the invited resource; a mismatched email is refused.
- A role the issuer may not hold is never held by its subjects, whatever an invitation says.
- A host becomes ready once every issuer has been fetched once; an issuer outage after that refuses new sign-ins
  from it and nothing else.
- `person-end` ends every session and admission of one person at the next call on every instance.
- A person who signs in under a new pair with their current verified email is the same person at once; nothing is
  merged on an email the issuer did not state it verified, on an address the person has left behind, or into an
  ended person.
- After `person-link` joins two ids, the newer id is never signed again, its admissions and grant rows are the
  earlier id's, and a declared `linked` step got both ids whether or not it succeeded.

## 9. Decisions

**The owner's decision, 2026-12-25: merge automatically on the verified email.** The question put was SD-034's
open question 5 in this host's form: a person whose verified email batten already holds arrives with a new `(issuer,
subject)`, for example after recreating their account at the issuer or from a second issuer; is it the same
person? This record is proposed with the answer that it is, consistent with their earlier answer to SD-034's
question 4 ("We should merge. Any invited user should still be tied to a verified email so we should be able to
treat Email as a merge key. We should never allow account creation without email validation"). The answer closes
SD-034's question 5 as well; it is recorded here, and SD-034's question 5 points here. 3.10 says when a merge
happens, when it is refused, and what it writes.

What the choice accepts, as it was put: whoever controls a verified address later inherits everything the earlier
holder of that address was admitted to, with no invitation, so a merge is the main way to take over a person, and
the refusals of 3.10 are its guard. What it gains: no operator step, and no lost continuity for a person who signs
in under a new identity with the same verified email. Two ways an address passes to someone else are closed by
rule within the decision: only a person's current address is looked up, so an address they have left behind does
not lead to them, and `person-end` clears the person's current address, so an address reissued after offboarding
finds nobody and its new holder is a new person (3.10). What a taken-over connected container host can still do is a
known limit with its recovery step (3.10; **proposed (connected host only, SD-040 4.1)**). A reassigned address works in both directions: when an address
passes to a new holder while the earlier holder was never ended (a role mailbox handed to a new employee, for
example), the new holder merges into the earlier person, and **the earlier holder, still signing in under their own
pair, also sees everything the new holder does**. The runbook's `person-end` at offboarding (3.8) is what prevents
it.

**Open to the owner: may an email the operator has marked as trusted for an issuer (`"issuer"`), which the token
does not state as verified, merge a new sign-in into an earlier person?** The first deployment's issuer is expected
to send no `email_verified` (3.2, to be confirmed by run A), so without this the merge decided above has no effect
there. No other documented claim closes the gap: that provider's documentation describes `email_verified` for
issuers it federates with, not for the tokens it issues, and the claim it offers instead, `xms_edov`
([optional claims](https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference)), states that
the address's domain belongs to the tenant and was verified by its administrator, not that the person proved the
mailbox; a customer's address at their own domain is not such an address. So naming another claim per issuer would
not help on the first issuer.

The answer covers both sides of a merge together: the arriving pair's email, and the address of the person it
lands on, which is written only from an email the token states as verified until then (3.10).

- **Yes**, for an issuer the operator has marked `"issuer"` after a real sign-in showed how it behaves: both sides
  switch from "stated as verified" to "counts as verified" together. A person
  who recreates their account, or whose client registration changes, is their earlier self at once, as decided.
  The cost: the merge then rests on the operator's word about the issuer rather than on the token. If the issuer
  ever issues an address it has not proven, for example after another sign-up method is turned on there, whoever
  holds that address inherits the earlier person.
- **No**: a merge happens only on stated claims on both sides. On the first issuer, nobody holds a current address,
  so a person who recreates their account, or whose client registration changes, is a new person, with none of
  their admissions, rows or history, and must be invited again or linked by an operator's `person-link`.

**Recommended: yes**, for an issuer marked `"issuer"` after run A, because its addresses already redeem invitations
on that same trust (3.2, and the SD-034 question 6 row of 3.10), so the merge rests on the same trust that already
lets those addresses redeem invitations; what differs is the reach: a wrongly issued address then takes over
everything the earlier person had, not just one invited scope. Until the owner answers, the record holds the safe reading: no merge on an unstated email. The answer
goes into 3.2, 3.10 and the tests (the `merge_unverified` row under `"issuer"`).

**The owner's decision, 2026-12-25 (item 656): encrypted renewal key.** May Batten keep an encrypted key that renews
a person's sign-in? The owner answered: `"Yes, until they sign out or the session ends"`. The encryption key is not
in PostgreSQL; the renewal key is deleted when the person signs out or the session ends (3.3, 3.4, 3.8;
CONTRACT-017).

**Open design questions (not decided by this record):**

- Whether an `"issuer"`-trusted email (without `email_verified`) may merge a new sign-in into an earlier person (above).
- Cipher, key format, key rotation and re-encryption strategy for the encrypted renewal key, and behavior when the
  identity provider revokes a refresh token.
- Which OIDC claim(s) carry groups, group overage handling, and whether groups refresh when the renewal key is used.
- Neutral person-id prefix for people signed in over OpenID Connect (and how it relates to `invited:` on the host
  without Databricks).
- What to name the operator CA bundle setting on the host without Databricks (currently `BATTEN_LAKEBASE_CA_FILE` on
  Databricks hosts).

**Decided in this record and proposed with it:**

- The session bounds are operator settings with defaults of 12 hours idle and 7 days in all. Where people are
  removed at the identity provider and not in batten, the operator sets the maximum to 1 day, and the runbook ends
  the person in batten first (3.2, 3.8).
- Trusting an issuer's email without the `email_verified` claim is an operator setting per issuer, off by default.
  It is expected to be needed for the first deployment; turning it on for that issuer is the owner's decision once
  run A confirms the claim is missing (3.2).
- No JOSE library: the verifier is batten's own, over `cryptography` (section 4).
- **Proposed (connected host only, SD-038/SD-040):** no roster on the connected container host in the first release
  (3.1).
- `person-link` stays, for two ids of one human that no email ties; it moves admissions and grant rows, and starts
  the optional `linked` step, which is not started at a merge (3.10).
