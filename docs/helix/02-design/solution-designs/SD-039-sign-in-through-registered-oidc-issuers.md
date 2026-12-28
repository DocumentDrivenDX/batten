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

**Status**: Accepted. Nothing is built. This record is written for the host without Databricks (accepted design
`batten-outside-databricks.md`, 2026-12-25; SD-047) and holds for a host connected to a workspace as well. It does
not depend on SD-038 or SD-040, which remain proposals; passages that only concern a host connected to a Databricks
workspace are marked **Proposed (connected host only)**. On 2026-12-25 the owner allowed Batten to keep an encrypted
key that renews a person's sign-in (`"Yes, until they sign out or the session ends"`). Identity is strictly
`(issuer, subject)` with no automatic account merging by email (even verified email), and renewal security
properties are specified in section 3.4. Batten is read at `24080727`.

## 1. The question

A Batten host without Databricks has no platform proxy to sign people in. Applications on it serve
people who sign in through a company's own OpenID Connect identity provider (and external people who
join by invitation, SD-034), and must pass the same gate, roles, entitlements and audit as on every
host. The same sign-in source also holds for a host connected to a Databricks workspace.

Principles from section 3 of the accepted design (`batten-outside-databricks.md`, 2026-12-25):

- The host checks the sign-in itself, with a company's sign-in service over OpenID Connect. A person
  is the pair of issuer and subject, never the email address.
- A header in which a proxy names the person is refused if it is not signed.
- Groups come from the sign-in. If it reports none, or if the group claim is missing or incomplete,
  issuer-managed roles are not granted; roles are given only by invitation or by the operator's list.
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
4. **The subject is `(issuer, subject)`, never an email**
   ([OIDC Core 1.0 §5.7](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability)). Email is used only
   for contact and verified invitation redemption bound to the tenant and exact `(issuer, subject)`, never for
   automatic account merging (even when verified).
5. **Unsigned platform or proxy headers naming a person are refused.** There is no operator option to trust
   unsigned headers: the host selects `OidcSignIn` from its platform/approved settings.
6. **The operator declares which issuers may hold which roles**, so a staff role can never be held by a subject of a
   customer tenant.

Acceptance: a tampered or expired token, a wrong audience and a forged header are refused; `POST` sign-out
invalidates the server session and deletes any encrypted renewal credential before redirecting.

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
    email: str | None          # contact or verified address for invitation redemption only; never an identity or merge key
    groups: tuple[str, ...]    # complete groups reported by the sign-in; empty when absent or incomplete
```

This record implements one source behind it, `OidcSignIn`. What it gives each part of that shape:

- `identify` reads the session row (3.4) and answers `SignedIn` or one of the reasons of 3.4.
- `SignedIn`: `issuer` is the registered issuer URL; `subject` is the ID token's `sub`; `session` is the session
  handle of 3.4; `expires` is the session's absolute expiry, a timezone-aware UTC time, never `None`; `email` is the
  token's email, only as 3.6 allows; `groups` are the complete groups reported by the sign-in (empty when absent,
  malformed, or incomplete).
  **`SignedIn` carries no person token and no renewal credential.** Any encrypted renewal credential stays in
  PostgreSQL (3.4) for host-internal token renewal and exchange only, never in `SignedIn` and never exposed to
  application code.
- `still_signed_in` reads the same row (3.8).
- `ready` is the startup readiness flag of 3.5: set once every configured issuer has completed an initial valid
  discovery and JWKS fetch, and never cleared by a later issuer outage.
- `routes` are the routes of 3.3, under `/_batten/sign-in/`.
- `sign_in` is `/_batten/sign-in/`, the entry route of 3.3. The gate sends a `GET` with no session whose `Accept`
  prefers `text/html` there with `303`, the requested path as `return`; with one issuer the entry goes straight on to
  that issuer, and with more it shows a page with one link per issuer.

Every host runs exactly one identity source. On the host without Databricks, the host selects `OidcSignIn` from its
host configuration and approved settings, with no fallback to unsigned headers. **Proposed (connected host only,
SD-038):** moving the existing Databricks Apps headers source and local fixture source behind the same seam and
choosing between Apps and `databricks-container` via two Batten launchers with no default platform is SD-038's
proposal (not required by this record).

**The host, not the source, turns `SignedIn` into an `Actor`.** On the standalone host without Databricks, roles
come from three explicit admission paths, each subject to issuer-level role filtering (3.7):

- **Issuer-managed groups from sign-in:** when configured for the issuer and the token carries a complete, valid
  group claim, the host maps those group identifiers to declared roles through the operator's approved settings.
  **Missing, empty, malformed, or incomplete group claims (including overage indicators such as `_claim_names` /
  `_claim_sources` or `hasgroups`) never grant issuer-managed roles**; they fail closed to zero group-derived roles.
- **Operator's approved list (roster):** on the standalone host without Databricks, the operator may declare roles
  keyed strictly by `(issuer, subject)` (never email).
- **Invitations (SD-034, section 3.10):** verified invitation redemption bound to the tenant
  (application/deployment) and exact `(issuer, subject)`.

On every authenticated request across all replicas, within a single tenant a person signing in through one
`(issuer, subject)` pair maps to **one permanent `person_id`** and receives the **union of active roles granted to
that same bound `(issuer, subject)` / `person_id`** across all three doors—issuer-managed group mappings
(`sign_in_group_roles` from complete, valid group claims; missing, empty, malformed, or incomplete group claims
grant zero issuer-managed roles), the standalone tenant roster (`sign_in_roster`, keyed by `(issuer, subject)`), and
live tenant- and `(issuer, subject)`-bound invitation admissions (`invitation_admissions` held by that `person_id`)—
**intersected with** the issuer's currently allowed `roles` list (`sign_in_issuers.allowed_roles`, 3.7). This
single-identity role union across a tenant's doors never performs automatic cross-issuer or cross-email identity
merging across different `(issuer, subject)` pairs (3.6, 3.10). A signed-in person with no effective role after
filtering passes no gate (`403`). **Proposed (connected host only, SD-038/SD-040):** refusing any roster entry at
start on the Databricks-connected container host in the first release (limiting that host to invitations only)
applies only to that connected host, not to the standalone host without Databricks.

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
  registering an issuer: changing `clientId` can give every person from that issuer a new subject (3.6). Because
  Batten never merges accounts automatically by email, every returning person with a new `(issuer, subject)` pair
  is a distinct identity with none of their earlier admissions, rows or history, and must be invited again, added to
  the roster, or explicitly linked (if unbound) by an authorized operator with `person-link` (3.10). The start check
  stays for that reason.
- `clientSecret` names a secret the host reads through CONTRACT-028 (through the host's configured secrets binding,
  e.g. `directory:` mounted secret files on the host without Databricks, per SD-043), at each code exchange, renewal,
  or revocation call, so a new secret takes effect without a restart. The client authenticates with
  `client_secret_basic`.
- **Groups (optional).** If the issuer is configured to report groups and the token carries a complete, valid group
  claim, the host reads them for role mapping against the authoritative shared `sign_in_group_roles` table in
  PostgreSQL (3.1, 3.4, 3.7). **Missing, empty, malformed, or incomplete group claims (including overage indicators)
  cannot grant issuer-managed roles**; any access then requires standalone roster membership or invitations. Exact
  claim name and whether groups refresh on renewal are open questions (section 9).
- **Renewal (optional).** When a host needs to renew a person's sign-in token past its ~1 hour lifetime (for example
  for governed company tables in CONTRACT-017), the operator enables renewal for that issuer, requesting
  `offline_access` and keeping the encrypted renewal credential in PostgreSQL (3.3, 3.4). When renewal is not
  enabled, `offline_access` is not requested and any access or refresh token is dropped. Renewal requires an
  externally provisioned key via CONTRACT-028, a maintained AEAD construction with key version and rotation path,
  atomic replacement, fail-closed verification, local deletion on sign-out/expiry/offboarding/issuer removal, and
  best-effort provider revocation as specified in section 3.4.
- `email` is `"claim"`, the default (the address is verified only when the token says `email_verified: true`),
  `"issuer"` (the operator attests that the issuer verifies every address it issues, so a token without the claim is
  taken as verified) or `"never"` (the issuer's email is never read, and nobody from it can redeem an invitation
  with an address). `"issuer"` is off unless the operator sets it for that one issuer. **It is planned as needed for
  the first deployment**: in a test tenant of the kind it will use, the ID token of a person who signed up with an
  emailed code carried `iss`, `sub`, `oid` and `email`, and `email_verified` was not recorded. The claims run
  (section 6, run A) confirms it, and tries a personal Microsoft account too. If it confirms, setting `"issuer"`
  for that issuer is the owner's decision then, not the operator's alone. Under all three settings, email governs
  **only** contact metadata and verified invitation redemption bound to the tenant and exact `(issuer, subject)`;
  email is **never** used for automatic account merging (3.6, 3.10).
- `roles` are the roles a subject of this issuer may hold (3.7). Active issuer status (`removed_at`) and allowed
  `roles` are synchronized in `sign_in_issuers`, while group-to-role mappings and standalone tenant roster entries
  are synchronized in `sign_in_group_roles` and `sign_in_roster` (3.4), so **issuer removal, role revocation,
  group-mapping revocation, and roster removal take effect on the next authenticated request across all replicas**,
  without waiting for every replica to restart.
- `idleHours` and `maxDays` bound a session (3.4). They are operator settings, 12 hours idle and 7 days in all by
  default, and may not be set over 24 hours idle or 30 days in all. A person deleted only at the identity provider
  keeps their batten session until it expires or a definitive renewal failure (such as `invalid_grant` or
  revocation) ends the session, because batten does not ask the issuer on every request; so the operator's
  offboarding runbook runs `person-end` in batten first, which acts at the next call (3.8). **Where people are
  removed at the identity provider and not in batten, the operator sets `maxDays` to 1.** The issuer usually signs a
  returning person in again without a prompt, so a short limit costs people little.

The start is refused when `access.signIn` is given on a host whose source is not `OidcSignIn`, when it is missing
on one whose source is, when two issuers share an `issuer` URL or an `id`, when a role in `roles`, group mappings,
or standalone roster is not declared by the release, when an issuer's `clientId` differs from the recorded one, when
renewal is enabled without an externally provisioned encryption key outside the database, or when the stores binding
lacks `identity` and `audit`. **Proposed (connected host only, SD-038/SD-040):** refusing a roster entry in the
environment applies only to the Databricks-connected container host in its first release.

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
   - When more than 10,000 attempts are open for the application, a new start is refused with `503`; the bounded
     background cleanup removes expired ones (3.4).
2. **Callback**: `GET /_batten/sign-in/callback/{id}?code=…&state=…`.
   - The `state` in the query must equal the one in the cookie, in constant time, and must find an open attempt
     for the issuer `{id}`, which is consumed in the same statement (it can be used once). Otherwise the answer is
     the uniform refusal and the audit says `state_mismatch` or `attempt_unknown`. When the issuer's discovery
     document advertises `authorization_response_iss_parameter_supported`, the callback's `iss` must equal the
     registered issuer ([RFC 9207](https://www.rfc-editor.org/rfc/rfc9207)), or the audit says `issuer_mixup`.
     An `error` from the issuer is audited as `issuer_error` with its code only, never its description.
   - The host verifies that the issuer is still active (`removed_at IS NULL` in `sign_in_issuers`, 3.4) and exchanges
     the code at the token endpoint, with the verifier, the redirect URI and the client secret.
     - **When renewal is enabled for the issuer** (owner-allowed, 2026-12-25: `"Yes, until they sign out or the session ends"`):
       the start request may include `offline_access`, and the host encrypts the renewal credential (refresh token)
       using the externally provisioned key and a maintained AEAD construction with key version (3.4), storing it in
       the session row for as long as the session lasts. The credential is deleted when the person signs out or the
       session ends (3.4, 3.8). Neither the renewal credential nor any renewed or exchanged token is exposed to the
       application, put in `SignedIn`, or logged or audited. Downstream providers receive only audience-scoped
       tokens made for them (CONTRACT-017).
     - **When renewal is not enabled for the issuer**: `offline_access` is not asked for, and any access token or
       refresh token in the answer is dropped, never stored or logged.
   - It verifies the ID token (3.5). On success it creates a session (3.4), clears the attempt cookie, sets the
     session cookie and redirects to the attempt's return path. **If the browser already held a live session, that
     row is ended** (`ended_reason = 'replaced'`) and its encrypted renewal credential is deleted immediately, not
     only overwritten in the cookie, so a shared machine keeps no earlier person's session.
3. **Sign-out**: `POST /_batten/sign-in/out`, with the gate's matching `Origin` check (3.9).
   - **Strict ordering:** The host **commits** the server session invalidation (`ended_at`,
     `ended_reason = 'sign_out'`) and **deletes its encrypted renewal credential (`NULL`) in PostgreSQL BEFORE**
     clearing the cookie and sending any redirect.
   - After the local commit succeeds, if renewal was enabled and the issuer's discovery metadata advertises an
     `https` `revocation_endpoint`, the host attempts best-effort provider token revocation (3.4) without blocking
     or undoing the local sign-out.
   - Issuer sign-out (RP-initiated logout) may follow: the host clears `__Host-batten-session` and answers `303` to
     the issuer's registered/discovered `https` `end_session_endpoint`, if present, with `client_id` and the
     registered `post_logout_redirect_uri=<origin>/`, or answers `303` to `/` if not.
   - Per [OpenID Connect RP-Initiated Logout 1.0](https://openid.net/specs/openid-connect-rpinitiated-1_0.html),
     because Batten does not keep the ID token and sends no `id_token_hint`, the issuer may prompt the person to
     confirm sign-out (and may decline automatic redirect back). Because local session invalidation and renewal
     credential deletion already committed before redirecting, declining or failing issuer logout never leaves an
     active Batten session.
   - Sign-out is never a `GET`, so no page elsewhere can sign a person out.

ID tokens never come from the browser: there is no implicit or hybrid flow and no `form_post`. The only token batten
verifies is the one it fetched itself over TLS from the issuer's token endpoint.

### 3.4 Sessions, renewal credentials, and bounded cleanup

**A session is a row in the stores schema, and the cookie holds only a random id.**

- The cookie is `__Host-batten-session`: 256 random bits, `Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`, no
  `Domain`. The `__Host-` prefix makes browsers refuse it unless it is host-only, `Secure` and at `/`. It has no
  `Max-Age`: it ends with the browser or with the row.
- The row holds the SHA-256 of the id (never the id), the issuer, the subject, the email or none and whether the
  token stated it verified (`email_verified` as the JSON boolean `true`) strictly as contact/invitation metadata
  (never as a merge key), the complete groups reported at sign-in (empty when absent or incomplete), optional
  `encrypted_renewal_key`, `renewal_key_version`, and `initial_nonce_hash` (all nullable; present only when renewal
  is enabled for the issuer, and cleared to `NULL` when the session ends; `initial_nonce_hash` stores only the
  SHA-256 of the initial sign-in `nonce` solely to verify an echoed `nonce` on a refreshed ID token per
  [OIDC Core 1.0 §12.2](https://openid.net/specs/openid-connect-core-1_0.html#RefreshTokenResponse) and is never
  exposed in `SignedIn` or logs), a monotonic credential generation counter for atomic replacement and shared
  renewal claim/outcome state for that generation (below), the creation time, the last-seen time, the idle and
  absolute expiry, and when and why it ended.
- `identify` hashes the cookie and reads the session row together with the issuer's current `sign_in_issuers` state
  (`removed_at`, `allowed_roles`) and the authoritative shared authorization tables (`sign_in_group_roles`,
  `sign_in_roster`, and live `invitation_admissions` via `identity_links`, below) in one combined PostgreSQL read
  or read transaction (with no cross-request stale authorization cache, on every replica; it does not read or decrypt
  the renewal credential). **Proposed (connected host only, SD-040):** also folding SD-040's removal read and
  table-model digest read (SD-040 3.6 and 3.8) into that statement applies to the two-host connected deployment.
  If the issuer is marked removed (`removed_at IS NOT NULL`), the answer is `issuer_removed`; a row that has ended or
  expired, or is not there, is `session_ended`, `session_expired` or `no_session`. A cookie that is not 43 URL-safe
  characters is `malformed` and reads nothing.
- The last-seen time is written at most once a minute per session, so the idle expiry moves without a write per
  request.
- A subject holds at most 20 live sessions. The 21st ends the oldest and immediately deletes its encrypted renewal
  credential (and `initial_nonce_hash`).
- Sign-out, idle or absolute expiry, replacement, eviction, `person-end`, definitive renewal failure, or issuer
  removal sets `ended_at` and `ended_reason` once (the column is set-once by the same trigger as `revoked_at` and
  `removed_at`, SD-034 5.5) and **immediately sets `encrypted_renewal_key` and `initial_nonce_hash` to `NULL`**
  (never kept for the 30-day sweep window).
- **Bounded expiry cleanup independent of incoming traffic.** On-request checks (`identify` / `still_signed_in`) end
  expired rows and clear renewal credentials immediately when accessed. In addition, the host runs a **bounded
  periodic background cleanup** independent of incoming HTTP traffic (every 5 minutes by default, bounded so expired
  sessions are marked ended with `ended_reason = 'expired'` and their `encrypted_renewal_key` and
  `initial_nonce_hash` set to `NULL` within at most 15 minutes of idle or absolute expiry, even when traffic is
  zero). The same job deletes expired `sign_in_attempts`. Its update is idempotent
  (`WHERE ended_at IS NULL AND (idle_expires_at <= now() OR absolute_expires_at <= now())`), safe across multiple
  replicas, and uses the host runtime role's column-restricted `UPDATE` grants. The operator's 30-day sweep deletes
  ended or expired metadata rows older than 30 days whose credentials were already cleared (and clears any stray
  expired credentials as defense in depth).
- **Issuer-removal cleanup.** Removing an issuer (via the audited operator command `sign-in-remove-issuer <id>`
  and/or reconciliation with `access.signIn`) runs in one transaction: it sets `sign_in_issuers.removed_at`, ends
  every live session for that issuer (`ended_reason = 'issuer_removed'`), **immediately sets all their
  `encrypted_renewal_key` and `initial_nonce_hash` values to `NULL`**, and deletes all open `sign_in_attempts` for
  that issuer. Because `identify` and `still_signed_in` check `sign_in_issuers.removed_at` and session state on
  every call, issuer removal takes effect on the **next authenticated request across all replicas**.
- **Authoritative shared authorization state (cross-replica enforcement).** On the standalone host without
  Databricks, PostgreSQL (the stores schema, component `identity`) holds the single authoritative copy of every
  admission and role-filtering input so **no replica relies on stale per-process configuration or cached role
  state**:
  1. `sign_in_issuers` (`issuer`, `client_id`, `first_sign_in_at`, `allowed_roles`, `removed_at`) — active issuer
     status and per-issuer allowed role ceiling.
  2. `sign_in_group_roles` (`issuer`, `group_id`, `role`, `removed_at` or active-set rows reconciled atomically) —
     authoritative issuer group-to-role mappings.
  3. `sign_in_roster` (`issuer`, `subject`, `role`, `removed_at` or active-set rows reconciled atomically; keyed
     strictly by `(issuer, subject)`, never email) — authoritative standalone tenant roster admissions.
  4. `invitation_admissions` and `identity_links` (existing SD-034 tables in component `identity`) — authoritative
     tenant- and `(issuer, subject)`-bound invitation admissions (`removed_at IS NULL`) and permanent `person_id`
     bindings.
  Operator commands (`sign-in-remove-issuer`, `person-end`, and approved-settings reconciliation / operator role and
  roster commands) apply changes to `sign_in_issuers`, `sign_in_group_roles`, `sign_in_roster`, and
  `invitation_admissions` atomically in PostgreSQL transactions. Every replica reads those rows directly from
  PostgreSQL on every authenticated request and every `still_admitted` check (for streams and agent turns), with
  **no cross-request stale authorization cache**. If PostgreSQL cannot be read, the request fails closed
  (`session_unavailable`). Therefore revoking an issuer role, revoking or changing a group-to-role mapping, removing
  a person or role from the standalone roster, or revoking an invitation takes effect on the **next authenticated
  request across all replicas**.
- **Grants on the host without Databricks:** only the host's runtime role holds `SELECT` and `INSERT` on
  `sign_in_sessions` and `UPDATE` of `last_seen`, `ended_at`, `ended_reason`, `encrypted_renewal_key`,
  `renewal_key_version`, `initial_nonce_hash`, and the credential generation counter and renewal claim/outcome state only;
  `SELECT`, `INSERT` and `DELETE` on `sign_in_attempts`; `SELECT` and `INSERT` on `sign_in_issuers` (with `UPDATE` of `allowed_roles` and
  `removed_at` restricted to operator commands / approved config reconciliation); and `SELECT` only on
  `sign_in_group_roles` and `sign_in_roster` (with `INSERT`, `UPDATE`, and `DELETE` restricted to operator commands
  / approved config reconciliation).
  **Proposed (connected host only, SD-038/SD-040):** where the stores schema is shared by a Databricks App host and a
  connected container host on one Lakebase database (SD-040), only the container host's service-principal role (made
  with `databricks_create_role`; `stores-migrate --person-only-login` makes it a member of the second runtime role,
  SD-040 3.3, 3.9) receives those sign-in grants, and the App's login is granted nothing on them, so a staff host
  cannot create a session for an outside subject.

**Renewal credential specification (mandatory when renewal is enabled; [RFC 9700 §4.14](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14)).**

1. **Externally provisioned key.** The encryption key(s) come from an external secrets binding (CONTRACT-028, outside
   PostgreSQL). Startup fails closed if any issuer enables renewal and no active key is provisioned.
2. **Maintained AEAD construction, key version, and rotation path.** Renewal credentials are encrypted with a
   maintained AEAD construction from `cryptography` (such as AES-256-GCM or ChaCha20-Poly1305) using a fresh random
   nonce per encryption and associated data (AAD) binding the tenant/application, session id hash, issuer, and key
   version. The `renewal_key_version` is stored alongside the ciphertext. The external keyring supports one active
   write version plus one or more previous read-only decrypt versions:
   - New and replaced credentials are always encrypted under the active write version.
   - Reads decrypt using the stored `renewal_key_version`, failing closed if the version is unknown or retired.
   - Rotation completes by re-encrypting opportunistically on each renewal (or via an optional background/operator
     re-wrap) and letting remaining sessions age out under bounded `maxDays` before retiring the old key version.
   - **Exact key serialization format is left to implementation** once these behaviors are fixed.
3. **Single-flight renewal, atomic replacement, fail-closed verification, and outage handling.**
   [RFC 9700 §4.14.2](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14.2) describes rotation and reuse
   detection. Before calling the issuer token endpoint, the host must acquire an exclusive in-flight claim for
   the session's credential generation in shared PostgreSQL state (e.g. a bounded-lease generation lock or
   compare-and-set claim), checking that the session is live, the issuer is active, and the generation is retryable.
   **At most one issuer refresh per session credential generation may be in flight across all replicas.**
   Concurrent waiters on any replica make no issuer call; they wait for a bounded interval and re-read the
   committed outcome from PostgreSQL, observing the new generation on success. If no outcome is available within
   the wait bound, refuse the provider-dependent action. An abandoned or expired in-flight claim whose dispatch
   outcome is unknown makes that generation uncertain and unretryable; lease expiry never authorizes replay.
   When a refresh response returns a replacement/rotated refresh token, it is encrypted under the active key
   version and stored **atomically** with the generation advance and outcome using a row-locked / compare-and-swap
   PostgreSQL update requiring `ended_at IS NULL`, unexpired session, active issuer, matching generation and
   ownership of its current in-flight claim. If the session ended concurrently (sign-out, `person-end`, expiry,
   or issuer removal), the returning writer commits no renewal outcome or replacement credential; any replacement is
   discarded, best-effort provider revocation of the returned credential is attempted where applicable (point 5),
   and the session is never resurrected. Every renewal call runs over TLS (`client_secret_basic`, no redirects), and any ID token returned in the refresh response must pass the **renewal ID-token verification
   contract** of section 3.5
   ([OIDC Core 1.0 §12.2](https://openid.net/specs/openid-connect-core-1_0.html#RefreshTokenResponse): pinned
   `RS256`, `iss`, exact bound `sub`, client `aud`, `azp` where applicable, `exp`/`nbf`/`iat`, with `nonce` **not**
   required and never re-checked against the consumed `sign_in_attempts` row).
   - **Definitive renewal failure (fail closed immediately):** on decryption or AEAD authentication failure, unknown
     or retired key version, `invalid_grant` or provider revocation, ID-token verification failure or `(iss, sub)`
     mismatch (including a mismatched echoed `nonce`), unrecoverable rotation conflict, or issuer removal, the host
     **ends the session immediately** (`ended_reason = 'renewal_failed'`, or `'issuer_removed'` on issuer removal),
     immediately sets `encrypted_renewal_key = NULL` and `initial_nonce_hash = NULL`, and refuses the request
     ([RFC 9700 §4.14](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14)).
   - **Transient issuer, network, or JWKS outage:** on a timeout, network error, `5xx` response, or JWKS outage
     preventing verification of an uncached `kid` on a refreshed ID token, the host **refuses only the operation
     requiring fresh provider tokens** (never falling back to expired tokens or application credentials) while
     **keeping the existing Batten session and its stored renewal credential intact** until the session's own idle
     or absolute expiry.
   - **Ambiguous rotation:** if a token-endpoint timeout, dropped response after request dispatch, transient
     JWKS verification failure after a token response, or other transient failure leaves it uncertain whether
     the issuer consumed the rotating credential, mark that generation uncertain and unretryable in PostgreSQL
     before releasing the claim. Neither the leader nor any other replica may automatically present that credential
     again. Refuse the provider-dependent action with a transient / re-authentication-required refusal, preserve
     the Batten session until its own idle or absolute expiry, and require fresh interactive sign-in (or explicit
     operator/user re-authentication) to mint a new provider credential generation.
4. **Local deletion triggers.** `encrypted_renewal_key` and `initial_nonce_hash` (if present) are immediately set to
   `NULL` on sign-out (before redirect), idle or absolute expiry (both on access and via bounded background cleanup
   independent of traffic), replacement, 21st-session eviction, offboarding (`person-end`), definitive renewal failure
   (not transient outage), and issuer removal.
5. **Provider revocation ([RFC 7009](https://www.rfc-editor.org/rfc/rfc7009)).** When an issuer's discovery metadata
   advertises an `https` `revocation_endpoint`, the host attempts best-effort revocation (`client_secret_basic`,
   10-second timeout, no redirects, body-free audit) **after** local invalidation and local deletion commit on:
   - **sign-out** (3.3),
   - **offboarding (`person-end`)** (3.8), and
   - **issuer removal** (`sign-in-remove-issuer`, above).
   A failed revocation call or an absent `revocation_endpoint` never rolls back or delays local deletion; the outcome
   is audited by reason and HTTP status only (never the token). Passive background expiry cleanup deletes local
   credentials unconditionally without requiring provider calls.

**Why no cookie signing key.** The request expected cookie signing keys from the operator and a rotation for them.
A signed cookie lets a host trust a session without a read; batten reads anyway, because sign-out, issuer removal,
and role revocation must take effect across every replica at the next call. With a random id looked up in the ledger,
a forged cookie finds nothing, and there is no cookie signing key to hold, leak or rotate. If the ledger cannot be
read, the request is refused (`session_unavailable`), as SD-022 refuses on a failed pin read.

**Why an encrypted renewal credential in PostgreSQL (and not in the cookie).** Identity tokens typically last about
an hour, whereas a Batten session lasts up to 7 days by default. On 2026-12-25 the owner allowed Batten to keep an
encrypted key that renews a person's sign-in (`"Yes, until they sign out or the session ends"`). Keeping it
encrypted with an externally provisioned AEAD key outside PostgreSQL keeps the token off the browser, lets sign-out,
`person-end`, expiry cleanup, and issuer removal delete it immediately across all replicas, and prevents a database
dump alone from exposing renewal credentials.

**Attempts** are rows of their own, in the same component, keyed by the SHA-256 of the state, consumed by a single
`DELETE … RETURNING`, so a replayed callback finds nothing on any replica.

**Five new tables** in PostgreSQL 18 (the stores schema, component `identity`): `sign_in_attempts`,
`sign_in_sessions`, `sign_in_issuers` (`issuer`, `client_id`, `first_sign_in_at`, `allowed_roles`, `removed_at`),
`sign_in_group_roles` (`issuer`, `group_id`, `role`, `removed_at`), and `sign_in_roster` (`issuer`, `subject`,
`role`, `removed_at`), alongside the existing SD-034 `invitation_admissions` and `identity_links` tables in
component `identity`. They are added by a stores migration and run by the operator's commands, as every stores
migration is. The serving host never migrates.

### 3.5 Verifying the ID token

Token and key validation **must use a maintained OIDC or JOSE library** (backed by `cryptography`, for example
`PyJWT` with `cryptography`, `joserfc`, or `authlib`) for JWT/JWS parsing, JWK parsing, and cryptographic signature
verification, following
[OIDC Core 1.0 §3.1.3.7 (ID Token Validation)](https://openid.net/specs/openid-connect-core-1_0.html#IDTokenValidation)
and [RFC 8725 §3.1 (Perform Algorithm Verification)](https://www.rfc-editor.org/rfc/rfc8725.html#section-3.1).
Batten does not hand-roll cryptographic JWT/JWS parsing or signature verification.

**`RS256` is acceptable for the first supported issuers.**

1. **Envelope and header.** Reject tokens over 16 KiB or with malformed structure (`token_malformed`). Reject any
   `jku`, `jwk`, `x5u`, `x5c` or `crit` header (`token_alg`).
2. **Algorithm pinning ([RFC 8725 §3.1](https://www.rfc-editor.org/rfc/rfc8725.html#section-3.1)).** Pin the allowed
   algorithm explicitly in the library verifier (e.g. `algorithms=["RS256"]`). The algorithm is **never** selected
   from the JWT header; `none`, symmetric algorithms (`HS*`), and any unpinned algorithm are rejected (`token_alg`).
3. **Key selection and validation.** Require a `kid` header matching a key in the issuer's cached JWKS. Accept only
   keys with `kty` `RSA`, `use` `sig` or absent, `alg` `RS256` or absent, modulus from 2048 to 8192 bits, and odd
   exponent from 65537 to `2^32`. Keys failing these checks are excluded when the JWKS is loaded; a JWKS containing
   duplicate `kid` entries is rejected whole (`issuer_keys`). Keys without a `kid` are never used, so **an issuer
   that publishes keys without a `kid` is not supported**. A signature failure, or a `kid` still absent after the
   single throttled refetch below, is `token_signature`; no cached JWKS held yet is `issuer_keys`.
4. **Initial sign-in claims validation ([OIDC Core 1.0 §3.1.3.7](https://openid.net/specs/openid-connect-core-1_0.html#IDTokenValidation)).**
   - `iss`: must equal the registered issuer URL byte for byte (`token_issuer`).
   - `aud`: accept both standard forms of a single audience—the scalar string `"<clientId>"` and the single-element
     array `["<clientId>"]`—and reject missing, mismatched, or multi-audience tokens (`token_audience`).
   - `azp`: where applicable (whenever `azp` is present, and if multi-audience tokens were ever permitted per OIDC
     Core §3.1.3.7), `azp` must equal `clientId` (`token_audience`).
   - `exp`: must be in the future within the clock skew (`token_expired`).
   - `nbf`, if present: must not be in the future within the clock skew (`token_not_yet`).
   - `iat`: must not be in the future within the clock skew and must be at most 10 minutes old (`token_expired`).
   - `nonce`: required on initial sign-in; must equal the open attempt's stored `nonce` in constant time
     (`token_nonce`).
   - `sub`: 1 to 255 printable characters (`token_subject`).
   - Wrong claim types (for example a non-finite number or a string where a numeric timestamp belongs) are
     `token_claims`.
5. **Clock skew is 60 seconds**, both ways. The host's clock is the platform's.

**ID tokens returned on renewal ([OIDC Core 1.0 §12.2](https://openid.net/specs/openid-connect-core-1_0.html#RefreshTokenResponse)).**
When a refresh/renewal response includes an ID token, the host runs the same maintained OIDC/JOSE verifier with the
same envelope and header checks, explicitly pinned algorithm (`RS256`—never selected from the JWT header), `kid`/JWKS
key checks (steps 1–3), 60-second clock skew, and strict claim typing, under these renewal-specific claim rules:

- `iss`: must equal both the registered issuer URL and the session's bound issuer byte for byte (`token_issuer`).
- `sub`: must equal the session's bound `subject` byte for byte (`token_subject`)—renewal can **never** switch a
  session's identity.
- `aud`: scalar string `"<clientId>"` or single-element array `["<clientId>"]` (`token_audience`).
- `azp`: where applicable (whenever `azp` is present), must equal `clientId` (`token_audience`).
- `exp`: must be in the future within the 60-second clock skew (`token_expired`); `nbf`, if present, must not be in
  the future within the 60-second clock skew (`token_not_yet`).
- `iat`: must be freshly issued—not in the future within the 60-second clock skew and at most 10 minutes old
  (`token_expired`).
- `nonce`: **not required and never re-checked against the consumed initial `sign_in_attempts` row** (which was
  deleted at callback, 3.3 and 3.4). Per OIDC Core 1.0 §12.2, a refresh-response ID token SHOULD NOT include a
  `nonce` claim; when `nonce` is absent, verification succeeds. Only if a provider does include a `nonce` claim in a
  refreshed ID token is its SHA-256 verified in constant time against the session's stored `initial_nonce_hash`
  (`token_nonce`), enforcing OIDC Core §12.2's original-nonce rule without retaining or reusing the consumed attempt.

If a refreshed ID token cannot be verified because JWKS is transiently unreachable for an uncached `kid`, that is a
**transient outage**: refuse only the operation requiring fresh provider tokens and keep the existing session and
stored renewal credential intact until the session's own expiry, marking its generation uncertain and
unretryable as specified in 3.4. If the refreshed ID token fails signature,
algorithm, or claim verification (including `(iss, sub)` mismatch or a mismatched echoed `nonce`), that is a
**definitive renewal failure**: end the session immediately (`ended_reason = 'renewal_failed'`), clear
`encrypted_renewal_key` and `initial_nonce_hash`, and refuse the request (3.4).

Every failure refuses the sign-in with the uniform refusal and creates nothing; the reason goes to the audit record
only, at most ten times a minute each, as the gate's other reasons. **No input makes verification raise**: any other
parsing or library error becomes a refusal (`token_malformed`), never an unhandled exception, so a caller never
answers `500` and no error report carries the token.

**Strict JSON validation** applies to discovery documents and key sets (in addition to the maintained library's JWT
validation): no duplicate members, no `NaN` or infinity, nesting at most 32 deep, numbers within float range, and
every string valid Unicode that encodes to UTF-8 (a lone surrogate is refused). A discovery document or key set that
breaks it is a failed fetch.

**The outbound issuer calls.** Batten makes at most four kinds of call (discovery, JWKS, token exchange/renewal, and
optional best-effort RFC 7009 revocation), each with a 10-second time-out and a 64 KiB answer limit.

- **TLS** is verified against the locked `certifi` bundle by default, so the trust store changes only with a lock
  change. An operator may name another bundle file (for example behind an inspecting egress proxy). On Databricks
  hosts, the existing variable is `BATTEN_LAKEBASE_CA_FILE` (kept because shipped code and operator guides already
  read it); **proposed (connected host only, SD-038):** sharing `BATTEN_LAKEBASE_CA_FILE` between Lakebase and
  issuer calls applies on the connected host. What to name the CA bundle setting on the host without Databricks is an
  open question (section 9).
- **No redirects** are followed on any of the calls; a `3xx` is a failure.
- **Proxies from the environment are honoured**: `HTTPS_PROXY` and `NO_PROXY`, through the standard library's
  proxy handler. HTTPS goes through a proxy as a `CONNECT` tunnel, and TLS is checked end to end against the bundle
  above, so a proxy cannot alter discovery, keys, tokens, or revocations; a proxy that inspects TLS works only with
  an operator bundle that trusts it. Both variables are tested.
- **Every endpoint the discovery document names** (`authorization_endpoint`, `token_endpoint`, `jwks_uri`,
  `end_session_endpoint`, `revocation_endpoint`) must be `https`. A document that names another scheme is refused
  whole. **The endpoints may be on other hosts than the issuer, and private addresses are not filtered.** That rests
  on the operator's choice of issuer, on TLS against public roots, and on the calls being scoped to the issuer's
  metadata, keys, token exchange/renewal, and revocation; it is accepted. **The condition that makes it safe: a
  failed fetch audits only its reason and the answer's status, never the answer's body**, so an unexpected endpoint
  reflects nothing into the audit or the logs. A test asserts it.

**Startup readiness and provider/JWKS outage isolation.**

- **Startup readiness.** Each configured issuer runs its own independent background discovery and JWKS fetch loop,
  retrying with exponential backoff (from 1 second, doubling, at most 60 seconds). Every failure of a fetch, of any
  kind, is a failed fetch with backoff; the background task ends only when the host stops. **`ready()` becomes true
  once every configured issuer has completed at least one valid discovery and JWKS fetch**, preventing cold-start
  instances from receiving traffic before all issuers are initialized. During rolling deployments, already-ready
  replicas continue serving if one issuer is unreachable; on a full cold start while one issuer is down, the operator
  either waits for the issuer to recover or removes it from configuration.
- **Runtime outage at the issuing provider.** Once `ready()` is true, it is **never cleared** by a subsequent outage.
  When a provider or its JWKS endpoint fails at runtime:
  - Its last valid discovery metadata and JWKS remain cached in memory (a failed refresh never clears them).
  - Existing sessions issued by that provider continue intact until their own idle or absolute expiry. If an
    operation requires fresh provider tokens while the issuer, network, or JWKS (for an uncached `kid`) is
    transiently unavailable, **only that operation is refused** (never falling back to expired tokens or application
    credentials); the existing session and its stored renewal credential remain intact until expiry. If rotation
    is uncertain, that generation is unretryable across replicas pending re-authentication (3.4). By contrast, a
    **definitive** renewal failure (provider revocation / `invalid_grant`, ID-token verification or `(iss, sub)`
    mismatch, AEAD or key-version error, or issuer removal) fails closed immediately by deleting the stored renewal
    credential and ending the session (3.4, 3.8).
  - New sign-ins using keys already cached can still succeed while the token endpoint is reachable; if the token
    endpoint is unreachable, or if the issuer rotates to an uncached `kid` while JWKS is down, new sign-ins for
    **that issuer** fail closed (`issuer_keys`, `token_signature`, or provider error), and renewal operations
    requiring fresh provider tokens are refused without ending existing sessions.
- **Runtime outage impact on other configured issuers.** Discovery metadata, JWKS caches, locks, refresh schedules,
  backoff timers, and the 5-minute unknown-`kid` refetch throttle are **strictly isolated per issuer**. A discovery,
  JWKS, or token-endpoint outage (or slow/malformed response) at one issuer never degrades `ready()`, background
  refreshes, new sign-ins, renewals, or existing sessions for any other configured issuer.
- **Refresh cadence and non-blocking sign-in.**
  - The JWKS is kept for the answer's `max-age`, clamped between 5 minutes and 24 hours (1 hour if absent), and
    refreshed in the background when it lapses.
  - Discovery metadata is refreshed daily; endpoint changes are taken up and audited (`issuer_endpoints` with old and
    new values). **A failed rediscovery does not stop JWKS refresh** from the endpoints already held.
  - **A sign-in never waits on a background fetch**: fetches run outside the lock that guards the held set, one at a
    time per issuer, swapping in only when complete. The sole exception is the refetch for an unknown `kid`, bounded
    by the 10-second timeout and throttled to at most once every 5 minutes per issuer.
  - A key removed from an issuer's JWKS leaves the cache at the next fetch. Sessions do not depend on cached keys
    except when verifying an ID token returned during renewal (3.4).

### 3.6 The subject, and the email

- **The subject is the pair `(iss, sub)`.** OpenID Connect names those two together as the only stable identifier
  ([OIDC Core 1.0 §5.7](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability)). Stored as one string
  it is `oidc:` + the percent-encoded issuer + `:` + the percent-encoded subject, with nothing left unencoded but
  letters, digits and `-._~`, so the separator cannot occur inside either part. That string is the `subject` and the
  `user_id` the host gives the invited door (SD-034 5.4). It is never signed into the database: the signed person is
  the permanent id this host's invited door mints, `invited:` and 32 lower-case hexadecimal characters. **Proposed
  (connected host only, SD-040):** tying `invited:` to the `outside` signer prefix (SD-040 3.3 and 3.5) applies only
  to the two-host connected deployment.
- **Some issuers give a subject per application.** Microsoft's ID tokens say `sub` "is unique to a particular
  application ID" ([ID token claims](https://learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference)).
  So a new client registration at such an issuer gives every person a new pair. The client id is therefore part of
  the registration the operator keeps, and changing it is changing the issuer. **The operator guide says this where
  it describes registering an issuer**: because Batten never merges accounts automatically by email (even verified
  email), a person whose `(issuer, subject)` changes is a distinct identity and must be invited again, added to the
  roster, or explicitly linked (if unbound) by an authorized operator via `person-link` (3.10). The start check of
  3.2 stops the change happening by mistake. The real-issuer run checks whether `sub` changes across two
  registrations (section 6, run A) so the operator guide documents the effect of changing `clientId`. Identity is
  keyed exclusively on `(iss, sub)`; this design never substitutes a tenant-wide id (for example `oid`) in place of
  `sub`, and offboarding at the identity provider (a later request) may store one only as auxiliary metadata beside
  the admission. Within a single tenant, one `(iss, sub)` pair maps to one permanent `person_id` across the tenant's
  doors (3.1, 3.7, 3.10) and is never merged automatically with another `(iss, sub)` pair by email or across
  issuers.
- **Comparing addresses (invitation matching only).** Batten compares two addresses in one way for invitation
  matching: an address made only of ASCII characters is compared after folding the letters `A` to `Z` to lower case,
  and nothing else is changed. An address with any other character, in the local part or the domain, is never
  folded: it matches an invitation only when it is the same code point for code point. Full Unicode lower-casing is
  not used because it maps other characters onto ASCII letters (the Kelvin sign, U+212A, lower-cases to `k`), which
  could match a different mailbox. A domain in Unicode form is not converted to its ASCII form either: the standard
  library's IDNA codec applies the older mapping, which folds the Kelvin sign too, so a Unicode domain and its
  `xn--` form are two addresses here. Forms that a provider delivers to one mailbox but batten sees as two (dots or
  `+tags` in the local part at some providers, a Unicode domain and its ASCII form) therefore do not match. That
  direction is safe, and the rule is not to be replaced by a normaliser. **This rule replaces SD-034 5.2's
  lower-casing of the whole address on every host**, because one function serves the invitation match on the
  Databricks, local and container hosts alike: the builders change `_address` in the shared invitations code
  (`batten/invitations/_values.py`) itself, to fold `A` to `Z` only when every character is ASCII and otherwise to
  match exactly. Addresses are stored exactly as given, and both sides are folded by that function at comparison,
  never in storage; main stores the folded value today, so rows written before the change may hold a full-Unicode
  fold that cannot be undone, which the change's migration notes (no person outside a workspace has been invited
  before it).
- **What is not an address.** An email that contains a control character (NUL among them) or is longer than 254
  characters is treated as no email: the verifier gives `email` none and `email_verified` false, so no join fails
  at the store instead of refusing.
- **The email** is read only when the registration's `email` allows (3.2), only into `SignedIn.email`, and used
  **only** for contact metadata and verified invitation redemption bound to the tenant (application/deployment) and
  exact `(issuer, subject)`. Email—including verified email—is **never** used to identify, look up, or automatically
  merge accounts. The gate, the other doors, and the session never key on it. A test checks that no other code reads
  it.

### 3.7 Which issuers may hold which roles

On the standalone host without Databricks, admission and role calculation span all three paths of section 3.1,
backed by the authoritative shared PostgreSQL tables of section 3.4 (`sign_in_issuers`, `sign_in_group_roles`,
`sign_in_roster`, and `invitation_admissions` via `identity_links`) so every replica reads current state with no
stale per-replica authorization cache:

1. **Issuer-managed groups from sign-in (`sign_in_group_roles`):** mapped from complete, valid group claims against
   the authoritative shared PostgreSQL table reconciled from approved settings. **Missing, empty, malformed, or
   incomplete group claims (including overage indicators such as `_claim_names` / `_claim_sources` or `hasgroups`)
   cannot grant any issuer-managed role** (fail closed to zero group-derived roles).
2. **Operator's approved list / roster (`sign_in_roster`):** on the standalone host without Databricks, assigns
   declared roles to specific `(issuer, subject)` pairs (never email) in the authoritative shared PostgreSQL table.
   **Proposed (connected host only, SD-038/SD-040):** the Databricks-connected container host refuses roster entries
   at start in its first release.
3. **Invitation admissions (`invitation_admissions`, SD-034, section 3.10):** verified invitation redemption bound to
   the tenant (application/deployment) and exact `(issuer, subject)` (held by the bound permanent `person_id`).

The doors and gate enforce the issuer-per-role rule at every step:

- **At joining**, an invitation whose role the person's issuer may not hold is refused, `issuer_role`, before
  anything is written.
- **At every authenticated request across all replicas**, within a single tenant one `(issuer, subject)` pair maps
  to **one permanent `person_id`** and receives the **union of active candidate roles granted to that same bound
  `(issuer, subject)` / `person_id`** across the tenant's doors (`sign_in_group_roles` for complete sign-in groups,
  active `sign_in_roster` entries, and live non-removed `invitation_admissions`), **intersected with** the issuer's
  currently allowed `roles` list (`sign_in_issuers.allowed_roles`). Because every replica reads all four tables
  directly from PostgreSQL on every authenticated request (3.4), revoking a role from `sign_in_issuers.allowed_roles`,
  revoking or changing a group mapping in `sign_in_group_roles`, removing a person or role from `sign_in_roster`, or
  revoking an invitation in `invitation_admissions` takes effect on the **next authenticated request across all
  replicas**. This single-identity role union never merges different `(issuer, subject)` pairs automatically by
  email or across issuers (3.6, 3.10).
- **At start and config reconciliation**, every role in each issuer's `roles`, group mappings
  (`sign_in_group_roles`), and standalone roster (`sign_in_roster`) must be a role declared by the release.
  **Proposed (connected host only, SD-040):** requiring those roles to stay within the `outside` signer's roles
  (SD-040 3.3) applies only to the two-host connected deployment.

So an application that invites a customer into a staff role, by mistake or by a flaw in its own rules, admits
nobody, and a customer issuer with missing or incomplete group claims never gains issuer-managed roles.
**Proposed (connected host only, SD-040):** that the database accepts a host's signature only for its own issuers'
subjects is SD-040's proposal.

### 3.8 Sign-out, removal, streams and agent turns

| Event | What ends it | When |
| --- | --- | --- |
| Sign-out | Server session invalidated (`ended_reason = 'sign_out'`) and encrypted renewal credential (and `initial_nonce_hash`) set to `NULL` **before** redirect; best-effort RFC 7009 revocation attempted after commit; `still_signed_in` is false | The next call on every replica; an open stream at its next event or 15-second heartbeat; an agent turn at its next gate |
| Idle or absolute expiry | Refused on access AND ended (`ended_reason = 'expired'`) with encrypted renewal credential (and `initial_nonce_hash`) set to `NULL` by bounded background cleanup independent of incoming traffic | On access, or within at most 15 minutes of expiry even with zero incoming traffic |
| Admission, roster, group-mapping, or issuer-role revocation | `still_admitted` is false (if no effective roles remain) or revoked role is stripped from the effective role set (read directly from PostgreSQL `sign_in_issuers`, `sign_in_group_roles`, `sign_in_roster`, and `invitation_admissions`, 3.4) | The next authenticated request on every replica (on the connected two-host deployment: **proposed (connected host only, SD-040)** through SD-040 3.6's removal read folded with `identify`) |
| The operator ends the person (`person-end`, below) | Every live session and admission/roster entry of the person ended; every encrypted renewal credential (and `initial_nonce_hash`) set to `NULL`; best-effort RFC 7009 revocation attempted after commit | The next authenticated request on every replica |
| An issuer removed (`sign-in-remove-issuer` / removed from `access.signIn`) | `sign_in_issuers.removed_at` set; every live session ended (`ended_reason = 'issuer_removed'`); all encrypted renewal credentials (and `initial_nonce_hash`) set to `NULL`; open attempts deleted; best-effort RFC 7009 revocation attempted after commit | The next authenticated request on every replica |
| The person deleted at the identity provider | Nothing in batten until session expiry or a **definitive renewal failure** (such as `invalid_grant`, revocation, ID-token verification or `(iss, sub)` mismatch, or issuer removal), which fails closed immediately, deletes the stored renewal credential (and `initial_nonce_hash`), and ends the session (`ended_reason = 'renewal_failed'`, or `'issuer_removed'` on issuer removal). A **transient** issuer, network, or JWKS outage refuses only the operation requiring fresh provider tokens and keeps the existing session intact until its own idle or absolute expiry; uncertain rotation makes the credential generation unretryable pending re-authentication (3.4, 3.5) | Session expiry or next definitive renewal failure; the offboarding runbook runs `person-end` first |

**Ending one person.** One audited operator command, `person-end <issuer id> <subject>`, run as the other operator
commands are (ADR-025): in one transaction it ends every live session of every pair bound to the person that pair
resolves to (`ended_reason = 'operator'`) and sets their `encrypted_renewal_key` and `initial_nonce_hash` to `NULL`,
sets `removed_at` on every live `invitation_admissions` row (and removes/marks removed any `sign_in_roster` rows) of
that person in PostgreSQL, deletes the person's allow rows in the grant record (SD-042) and keeps their exclusions,
inserts a row in `identity_removals` (**proposed (connected host only, SD-040)** for cross-host removal
propagation, SD-040 3.6), and writes the required audit row `identity:ended` with the counts. After commit, it
attempts best-effort RFC 7009 provider revocation for any revoked renewal credentials (3.4). It prints the counts and
changes nothing if the pair is unknown. The operator guide's offboarding runbook for this host is:

1. Run `person-end` for the person's issuer and subject (shown in the audit of their admission), and check that it
   ended at least one admission/session/roster entry.
2. Then delete or disable the person at the identity provider.
3. Because Batten never merges accounts automatically by email, a new `(issuer, subject)` pair arriving later with a
   reissued email address never inherits the ended person's identity, admissions, grants, or history. If the same
   human returns under a new unbound pair, an authorized operator may link them explicitly with `person-link`
   (3.10), which is audited and based only on issuer records and audit logs, never on the person's word about the
   address.

The same question at the same places, so no new path: the agent policy and the stream authenticator ask
`still_admitted` today, and on this host that asks `still_signed_in` first (which checks both session state and
`sign_in_issuers.removed_at`) and recomputes effective roles through the issuer filter (3.7). A refused stream closes
with no error frame and an agent turn ends with `policy_denied`, as for group removal.

### 3.9 CSRF and origin

- The session cookie is `SameSite=Lax`: a cross-site `POST`, `fetch` or form carries no cookie.
- The gate's existing rule stays: every method but `GET` and `HEAD` needs `Origin` exactly the host's origin; a
  request with no `Origin` is refused. That covers sign-out and the join route.
- `GET` and `HEAD` must not change anything. Operations already keep to that (CONTRACT-001); the sign-in start
  writes only an attempt, which is harmless, and the callback is bound to the attempt cookie by `state`.
- The host header must be the configured host, as on the Databricks host.

### 3.10 Invitations, no email merge, and explicit account linking

SD-034's invitation, link and door are unchanged; this is its slice 5b, "the invited door on a host outside Apps".

1. The link is `<origin>/_batten/join#<id>.<secret>`. The join page is static and served to anybody; it reads the
   fragment into the tab's `sessionStorage` and drops it from the address bar.
2. With no session, the page goes to the entry, `/_batten/sign-in/?return=/_batten/join`, so it needs no issuer id
   and the one-or-many rule stays in one place. The person signs up or signs in at the issuer and comes back in the
   same tab, and the page takes the fragment from `sessionStorage`. **SD-034's open question, whether the fragment
   survives a first sign-in, falls away here**: batten owns the redirect. If the person finishes in another tab, the
   page asks them to open the link again, as SD-034 2.3 already does.
3. The page posts to the join route, which runs SD-034 5.2 with `Person(subject, user_id, email)` from `SignedIn`.
   Invitation redemption is bound to the **tenant (application/deployment)** and the exact **`(issuer, subject)`**.
   For an invitation with an address, the issuer's verified email must equal it (by the rule of 3.6). The admission
   is then held by the person's permanent id, and the `(issuer, subject)` pair is bound to that id: every later
   sign-in finds the person strictly by the pair, never by email.

**Who invites, and shared links.** Invitations are created by authorized operations and redeemed here. **Proposed
(connected host only, SD-040):** the two-host split where a staff person on the Databricks App invites a client's main
contact and an invitation written from the outside host must be to a role and scope kind marked `outside: true`,
rechecked by `joined` (SD-040 3.5), applies only to the connected two-host deployment. The door takes the role and
scope from the invitation, and the issuer-per-role rule (3.7) applies on top. A **shared link** carries no address,
so there is nothing for the email to equal. What the host requires instead is what the owner decided for SD-034's
question 4 and SD-034 5.11 records: nobody is admitted without a verified email. So for a shared link the email is
checked against the issuer's verification only (3.2, 3.6): a sign-in with no verified email cannot redeem it,
`email_unverified`. The verified email is stored with every admission, shared or not (a new `email` column of
`invitation_admissions`, slice 5a), strictly as contact and audit metadata—never as an identity or merge key. SD-035
does not decide this; it holds only that the signed subject is never an address.

**Gate denial when no effective role is held.** On the standalone host without Databricks, a signed-in person who
holds **no effective role** from any configured path—complete sign-in groups, standalone roster, or live invitation
admission, each filtered by the issuer's currently allowed `roles` (3.7)—passes no gate: every call is the uniform
`403` with `not_admitted` in the audit (or `not_invited` on deployments configured for invitations only).

**No automatic account merging by email.** Automatic account merging by email—including verified email—is removed and
never performed. Per
[OIDC Core 1.0 §5.7](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability), `(issuer, subject)` is
the only stable identifier. Email is used **only** for contact and verified invitation redemption bound to the tenant
and exact `(issuer, subject)`. An unseen `(issuer, subject)` arriving with an address already associated with another
person is treated as a distinct identity and never inherits that person's admissions, roles, grants, or history.
Contrast that with **single-identity role union across a tenant's doors** (3.1, 3.7): within one tenant, a person
signing in through one `(issuer, subject)` pair maps to one permanent `person_id` and receives the union of active
roles granted to that same bound `(issuer, subject)` / `person_id` across group mappings (`sign_in_group_roles`),
standalone roster (`sign_in_roster`), and tenant- and pair-bound invitations (`invitation_admissions`), capped by
`sign_in_issuers.allowed_roles` and with missing or incomplete group claims granting zero issuer-managed roles.
What is out of scope and never performed is automatic **cross-issuer or cross-email identity merging** between
different `(issuer, subject)` pairs.

**Explicit account linking: `person-link`.** When an operator needs to attach an additional **unbound**
`(issuer, subject)` pair to an existing person's permanent id (for example, after an account recreation or a
changed client registration confirmed through issuer records), the operator runs the audited command:

`person-link <target permanent id> <issuer id> <subject>`

in the operator profile (ADR-025). Its rules:

- **Explicit, authorized, and audited:** only an authorized operator command may bind a pair; each attempt writes
  the required audit row `identity:linked` recording the operator, target permanent id, issuer id, subject, and
  outcome (never the email address).
- **No reassigning a bound pair:** `person-link` binds **only an unbound `(issuer, subject)` pair** to an existing
  target permanent id. If the pair is already bound to a different permanent id, `person-link` **refuses** and
  writes nothing—it never reassigns a bound pair and never merges two existing permanent ids. If the pair is already
  bound to the exact target permanent id, it is an idempotent no-op.
- **No silently combining roles:** linking binds only an unbound `(issuer, subject)` pair to a single existing target
  permanent id—it never merges two existing permanent ids and never silently combines roles from another existing
  account or issuer. Once linked, requests authenticated by that `(issuer, subject)` pair evaluate roles strictly
  under section 3.7 for that bound pair / permanent id, capped by the signing-in issuer's `allowed_roles`. Granting
  any additional role requires an explicit invitation, roster entry, or group mapping.
- **Optional `linked` operation deferred:** an optional release operation `linked` (for migrating application-owned
  rows between two separate permanent ids) is **deferred** and out of scope for this record.

It runs in one PostgreSQL transaction under the application's join lock (SD-034 5.11), refusing unknown target
permanent ids or already-bound pairs naming another permanent id. Neither the binding nor its audit row can be
altered or deleted by the serving host's login.

**Failure and recovery.**

- **Standalone host without Databricks:** `person-link` commits the binding and `identity:linked` audit row
  atomically in PostgreSQL with **no staff-host dependency**. If PostgreSQL is unavailable or the transaction fails,
  nothing is written and the operator reruns `person-link` once PostgreSQL is reachable. Post-admission jobs (such as
  `joined`, or any future deferred post-link job if later adopted) run on the standalone host's own job runner: if
  the standalone host or job runner is down or the job fails, the committed database state stands (never rolled back)
  and the operator reruns the job/command once the standalone host is available. Handlers must be idempotent.
- **Proposed (connected host only, SD-040):** any dependency on a staff host to run batch jobs (`joined` or a future
  deferred `linked` step) or to propagate cross-host `identity_removals` applies **only** to the
  Databricks-connected two-host deployment. There, the link or admission commits before anything is started; if the
  staff host is not running, the operator reruns once the staff host is up.

**Proposed (connected host only, SD-040):** the two-host grants for `identity_links` and for the admissions'
`email` column are SD-040 3.9's proposal.

**SD-034's owner questions in this form:**

| SD-034 question | Here |
| --- | --- |
| 5. A known verified email arriving with a new user id | **No automatic merge by email, including verified email.** Identity is strictly `(issuer, subject)` ([OIDC Core §5.7](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability)). Use explicit, authorized, audited `person-link` (unbound pairs only) or re-invitation |
| 6. A one-time confirmation link for shared links | **Falls away.** Every person who redeems an invitation, shared or not, has an email the issuer verified, or they cannot redeem. Batten sends no confirmation link. Where the issuer gives no `email_verified` claim, turning on `"issuer"` for it (the owner's decision, 3.2) is the same trust for shared links as for addressed ones |
| A cap on open invitations per resource | **Still applies**, unchanged by sign-in. It belongs to SD-034's slice 4 ceilings; recommended there as an operator ceiling `maxOpen` per scope beside `maxUses` |
| Roles that need extra fields at joining | **Still applies**, unchanged by sign-in. The join page that asks for them is not built (ROADMAP); it is the same page on every host |
| 7. Trusting a platform-forwarded email | **Falls away** on this host. It is replaced by the per-issuer `email` setting (3.2) |
| Merging across doors (5.11, slice 4b) | **Automatic cross-issuer or cross-email identity merging across doors is out of scope** (never performed automatically; attaching an unbound pair requires explicit, authorized, audited `person-link`). Within a single tenant, one `(issuer, subject)` pair already maps to one permanent `person_id` and receives the union of active roles granted to that same bound `(issuer, subject)` / `person_id` across group mappings, standalone roster, and tenant/pair-bound invitations, capped by issuer `allowed_roles` and with missing or incomplete group claims granting zero issuer-managed roles (3.1, 3.7) |

## 4. Dependencies and the host lock

**Maintained OIDC or JOSE library required.** Token and key validation use a maintained OIDC or JOSE library backed
by `cryptography` (for example `PyJWT` with `cryptography`, `joserfc`, or `authlib`), plus `cryptography` itself for
AEAD renewal-credential encryption and `certifi` for default TLS roots. Outbound HTTP calls use the standard
library.

| Lock | Change | Why |
| --- | --- | --- |
| The host without Databricks lock (SD-047) | `batten-local`'s `sign-in` extra names a maintained OIDC or JOSE library (e.g. `PyJWT` with `cryptography`, `joserfc`, or `authlib`), `cryptography`, and `certifi` as direct requirements, and the Databricks-free container lock includes it with no `databricks-sdk` | So token/key validation, AEAD renewal encryption, and TLS trust roots use maintained libraries deliberately without pulling in Databricks libraries |
| **Proposed (connected host only, SD-038):** `databricks-container` (ADR-026) | The same `sign-in` extra included in SD-038's connected-host lock | Applies only if the connected container host is adopted |
| `databricks-apps` | None. The Databricks host does not load the sign-in extra | — |
| `local` | None. The local host keeps its fixture people; the sign-in is tested in the development environment | — |

The package `batten.hosting.signin` imports the `sign-in` extra's libraries, so it cannot be imported from an
install of the `local` lock alone; nothing on the local host imports it. None of the lock files,
`scripts/host_locks.py` or the digest tables change in this design.

**Decided: use a maintained OIDC or JOSE library.** Per
[OIDC Core 1.0 §3.1.3.7](https://openid.net/specs/openid-connect-core-1_0.html#IDTokenValidation) and
[RFC 8725 §3.1](https://www.rfc-editor.org/rfc/rfc8725.html#section-3.1), JWT/JWS parsing, JWK parsing, and signature
verification must be delegated to a maintained library with pinned algorithms (`RS256` acceptable for the first
supported issuers) rather than custom cryptographic parsing code.

## 5. Testing with no network

A **test issuer** in `tests/support/`: an RSA key pair made per test session, a discovery document, a key set, a
token endpoint, and an optional revocation endpoint, served by an in-process ASGI app through an injected transport,
so no test opens a socket. It issues tokens on request with any claim, header or key, which is what the refusals
need.

Every refusal and behavior is a test:

| Case | Expected |
| --- | --- |
| A token with one byte of its payload or signature changed | `token_signature` |
| `alg` `none` with an empty signature; `HS256` keyed with the issuer's public key in PEM and in JWK form; `RS384`; `alg` in lower case; a `jwk`, `jku`, `x5u`, `x5c` or `crit` header | `token_alg` |
| Valid `RS256` token validated by the maintained OIDC/JOSE library with pinned algorithm | Accepted |
| `aud` as scalar string `"<clientId>"`; `aud` as single-element array `["<clientId>"]` | Both accepted |
| `aud` another client; array without client; array with client and `azp` another; multi-audience array | `token_audience` |
| A `kid` not in the set; then the same after the 5-minute window, with the key added | Refused once, at most one fetch; then accepted |
| `exp` 61 seconds past; `nbf` 61 seconds ahead; `iat` 11 minutes old | `token_expired`, `token_not_yet`, `token_expired` |
| The token's `kid` names a key with `use: enc`, or with `alg: RS384`; a 1024-bit key | `token_signature`, the key being left out of the set |
| A key set with two keys of one `kid` | The set is refused; the sign-in fails with `issuer_keys` |
| A discovery document naming an `http` endpoint; any outbound issuer call answered with a redirect | Refused; nothing is followed |
| A callback at another issuer's path; an `iss` parameter unlike the issuer where discovery advertises it | `attempt_unknown`, `issuer_mixup` |
| A new sign-in in a browser holding a live session | Old row ended (`replaced`) and encrypted renewal credential set to `NULL` |
| Sign-out via `POST` with matching `Origin`, both with and without `end_session_endpoint` | Session invalidated and `encrypted_renewal_key = NULL` committed **before** `303` redirect (verified even if redirect is ignored) |
| Sign-out via `GET`; `POST` with missing or mismatched `Origin` | Refused (`origin` / method not allowed); session stays live |
| A start with a `clientId` unlike the recorded one; after `sign-in-client` | Refused, naming both; then starts |
| A roster in the environment of the connected container host (**proposed (connected host only, SD-038/SD-040)**) | Start refused |
| Standalone host admission: complete sign-in groups; standalone roster keyed by `(issuer, subject)`; verified invitation | Roles granted from each configured path, intersected with issuer's `roles` |
| Missing, empty, malformed, or incomplete group claim (including `_claim_names`/`_claim_sources` or `hasgroups` overage) | Zero issuer-managed roles granted (fail closed); access only via roster or invitation |
| Signed-in person with no effective role across groups, roster, and invitations | Uniform `403` (`not_admitted`, or `not_invited` on invitation-only deployments) |
| Issuer role revoked, group mapping revoked in `sign_in_group_roles`, roster entry removed from `sign_in_roster`, invitation revoked in `invitation_admissions`, or issuer removed (`sign-in-remove-issuer`) with multiple replicas | Enforced on the **next authenticated request across all replicas** via direct PostgreSQL read (no stale per-replica cache); issuer removal sets all its sessions' `encrypted_renewal_key` and `initial_nonce_hash` to `NULL` and deletes open attempts |
| Renewal enabled without externally provisioned key | Startup refused (fail closed) |
| Renewal enabled: AEAD encryption with AAD and key version; renewal disabled | Ciphertext + version in `sign_in_sessions`, never plaintext, never in `SignedIn` or logs; `offline_access` omitted and tokens dropped when disabled |
| Renewal key rotation: old read-only version decrypted, replacement encrypted under active version; retired version | Old version succeeds and rotates forward; retired/unknown version ends session (`renewal_failed`), sets credential `NULL`, refuses request |
| Renewal atomic replacement racing with sign-out, `person-end`, or issuer removal | Returning writer commits no renewal outcome or replacement; best-effort revocation where applicable; session never resurrected |
| Renewal ID-token verification (OIDC Core §12.2): absent `nonce` with valid `RS256`, `iss`, bound `sub`, `aud`, `azp`, `exp`/`iat`; echoed `nonce` matching or mismatching `initial_nonce_hash`; switched `sub`, wrong `iss`/`aud`/`azp`, unpinned `alg`, or expired `exp` | Absent `nonce` and matching echoed `nonce` accepted; mismatched echoed `nonce`, switched `sub`, wrong claims, unpinned `alg`, or expired `exp` end session (`renewal_failed`), clear `encrypted_renewal_key` and `initial_nonce_hash`, refuse request |
| Renewal definitive verification failure (`invalid_grant`, mismatched `iss`/`sub`, invalid ID token, AEAD tamper) | Fail closed: session ended (`renewal_failed`), `encrypted_renewal_key` and `initial_nonce_hash` set to `NULL`, request refused |
| Renewal transient provider outage (timeout, network error, `5xx` at token endpoint, or JWKS unreachable for uncached `kid`) | Refuses only the operation requiring fresh provider tokens; keeps existing session and stored renewal credential intact until expiry; no fallback to expired token or app credentials |
| Two replicas concurrently demand renewal of the same session generation at a rotating fake issuer that revokes the token chain on reuse | Exactly one token-endpoint request; the waiting replica observes the committed generation from PostgreSQL without triggering reuse revocation |
| Two replicas with a rotating fake issuer: timeout after the issuer consumes the token, or transient JWKS failure after the token response | Provider-dependent action refused; existing Batten session preserved; generation marked uncertain/unretryable in PostgreSQL; subsequent requests from either replica never automatically replay the possibly consumed credential; fresh re-authentication required |
| Renewal local deletion on sign-out, replacement, 21st-session eviction, `person-end`, issuer removal | Encrypted renewal credential set to `NULL` immediately, never kept for 30-day sweep window |
| Bounded background expiry cleanup with zero incoming HTTP traffic | Expired sessions marked `expired`, `encrypted_renewal_key = NULL`, expired attempts deleted within bounded window (≤15 min past expiry) |
| Provider revocation (RFC 7009) on sign-out, `person-end`, and issuer removal (after local commit); revocation endpoint failing or absent | Attempted best-effort after commit; failure never rolls back local deletion; audited by reason/status only (never token) |
| An unseen `(issuer, subject)` arriving with `email_verified: true` matching an existing person's email | **NOT merged**: treated as a distinct identity (`403` without separate admission or explicit `person-link`) |
| `person-link` for an unbound `(issuer, subject)` to an existing permanent id | Bound; `identity:linked` audit written without email; commits on standalone host with no staff-host dependency |
| `person-link` for an already-bound pair naming a different permanent id; for the same target id | Refused (no reassignment); idempotent no-op |
| `person-link` with linked pair from issuer with narrower `roles` than target permanent id | No silent role combination; roles filtered by linked pair's issuer `roles` cap |
| Standalone post-admission job failure (`joined`) when standalone job runner is down | Committed DB state stands; operator reruns command/job once standalone host is up |
| A `GET` with no session preferring `text/html`; the same preferring JSON | `303` to `/_batten/sign-in/` with the path as `return`; the uniform `403` |
| The entry with one issuer; with two; with `return` holding `"><script>` | `303` to start; page with one link per issuer carrying `return=%2F` and no injected markup |
| A key set or discovery document 60,000 `[` deep; with duplicate members; with `NaN` | Failed fetch with backoff; background task keeps running |
| A failed fetch whose answer body holds a marker string | Audit has reason and status only; marker appears in no audit row or log |
| An `exp` of 400 digits; a `nonce` or `email` holding a lone surrogate | `token_claims`; `token_malformed` |
| An email with a NUL or another control character; one of 255 characters | Treated as no email |
| Real key pairs with `e=3`, an even exponent, a 9000-bit modulus; an `n` of one character | Each key left out of the set; other keys kept |
| Address comparison: ASCII case-fold matches invitation; Kelvin sign (U+212A), dotted capital I (U+0130), `+tag`, `xn--` vs Unicode domain | ASCII matches; all others refused as mismatch |
| A slow refresh in flight while a sign-in's key is held | Sign-in does not wait |
| Discovery answering `503` past its daily refetch while keys answer | Keys still refreshed from held endpoints |
| Rediscovery naming new endpoints | Taken up and audited |
| `HTTPS_PROXY` set; issuer in `NO_PROXY` | Calls tunnel through proxy; calls go direct |
| `person-end` with a stream open on another replica | Every session and admission ended; stream ends at next heartbeat |
| Startup with one issuer unreachable; then reachable; then issuer A unreachable while issuer B stays healthy | Cold start not ready until all reachable; once ready, stays ready; issuer A fails closed only for uncached/new sign-ins/renewals while issuer B refreshes, sign-ins, and all existing sessions stay unaffected |
| The App's login inserting a session row (**proposed (connected host only, SD-040)**) | Refused by the grants |
| `iss` with a trailing `/`; wrong nonce; replayed callback; `state` not matching cookie | `token_issuer`; `token_nonce`; `attempt_unknown`; `state_mismatch` |
| `X-Forwarded-Email`, `X-Forwarded-User`, `X-Forwarded-Access-Token` with no session or with another person's session | Never read; stripped before app routes; session's person only |
| Forged, truncated, or other application's session cookie | `no_session` or `malformed` |
| Sign-out with a stream open; with an agent turn running | Stream closes at next heartbeat; turn ends at next gate |
| `return=//elsewhere`, `return=https://elsewhere`, `return=/\elsewhere`; `return=/a/b` | Redirect to `/`; to `/a/b` |
| Invitation to a role the issuer may not hold | `issuer_role` |
| Verified email unlike the invitation's | `email_mismatch` |
| `email_verified` false, absent, `"true"`, `1`, or `null` with `email: "claim"` (addressed and shared link); with `email: "issuer"` | `email_unverified`; admitted |

A browser test on the local cluster (nightly, as `bun run test:native`) runs the whole flow in Chromium against the
test issuer run as a local process with a sign-in page: sign-in, a call, joining by invitation across the sign-in,
`POST` sign-out, and the old cookie refused.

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
3. Whether discovery advertises `authorization_response_iss_parameter_supported` and `revocation_endpoint`.
4. **Whether `sub` changes across two client registrations**: register two clients and sign one person in through
   both. **Batten keys identity exclusively on `(iss, sub)` (3.6, section 9) and never substitutes a tenant-wide
   claim (such as `oid`) as the identity key.** If `sub` differs across client registrations, the operator guide
   records that changing `clientId` creates new `(iss, sub)` identities requiring re-admission or explicit
   `person-link` (3.2, 3.6, 3.10), and the `clientId` start check remains mandatory. Any tenant-wide claim is
   observed solely as diagnostic or future offboarding metadata, never as an identity key.
5. The `sub` across a deletion and re-registration with the same address (expected: a new `sub`, which is treated as
   a distinct identity because Batten never merges automatically by email, 3.10).

**Run B, through the host**, once on the host without Databricks with the same tenant:

6. An invited person creating their account with the emailed passcode and coming back to the join page in the
   same tab.
7. Sign-out through `end_session_endpoint` with no `id_token_hint`: per
   [OIDC RP-Initiated Logout 1.0](https://openid.net/specs/openid-connect-rpinitiated-1_0.html), confirm whether the
   issuer prompts to confirm sign-out and whether it redirects back (local session invalidation and renewal
   credential deletion already committed before redirecting).
8. The time from sign-in to first call through the container platform and its edge, warm, and **the time of an
   ordinary call, warm**, with the session and admission reads over the network to PostgreSQL.
9. With renewal enabled, a session continuing past one hour using the AEAD-encrypted renewal credential, verifying
   key rotation, fail-closed handling on revocation, and local deletion on sign-out.

Key rotation by the issuer cannot be forced; it is covered by the test issuer only.

## 7. Slices

Working days for one engineer, including tests and review rounds. None starts before this record is accepted.

| # | Slice | Needs | Days |
| --- | --- | --- | --- |
| 0 | This record | — | 1 |
| A | Run A of section 6, the claims: no batten code; the findings go into this record | a tenant, the owner's approval for a new one | 0.5 |
| 1 | The `IdentitySource` seam (3.1) on the host without Databricks (independent of SD-038) | — | 1.5 |
| 2 | Token and key validation via a maintained OIDC/JOSE library (`RS256` pinned, scalar and single-element array `aud`, `azp`), JWKS cache and discovery, startup readiness and per-issuer outage isolation, outbound calls (TLS default, no redirects, `https` only), and the test issuer, with every refusal of section 5; its own security review | — | 3 |
| 3 | `sign_in_attempts`, `sign_in_sessions` (AEAD encrypted renewal credential, key version, `initial_nonce_hash`, generation counter, shared renewal claim/outcome state, bounded background expiry cleanup independent of traffic), `sign_in_issuers` (`allowed_roles`, `removed_at`), `sign_in_group_roles`, and `sign_in_roster` (cross-replica authoritative authorization state): stores migration, grants, store port, in-memory store, PostgreSQL store, set-once rule, 30-day sweep, conformance suite | — | 2 |
| 4 | `OidcSignIn`: entry route and `sign_in`, callback per issuer, PKCE, `state` and `nonce`, return rule, cookies, new sign-in ending old row, code exchange with secret from CONTRACT-028, `POST` sign-out invalidating session and deleting renewal credential before redirect, opt-in AEAD renewal (external key, versioning, rotation, cross-replica single-flight renewal, ambiguous-rotation handling, atomic replacement, OIDC Core §12.2 renewal ID-token check, transient-outage vs. definitive-failure handling, best-effort RFC 7009 revocation), standalone group/roster admission and role filtering reconciled into PostgreSQL (`sign_in_group_roles`, `sign_in_roster`; missing/incomplete groups grant zero roles), `access.signIn` and start checks (`clientId` and `sign-in-client`), `sign-in-remove-issuer` and cross-replica role revocation, per-issuer `email` setting, `ready`, forged headers ignored; contract text in CONTRACT-001, CONTRACT-004 and CONTRACT-017, and operator guide | 1, 2, 3, host without Databricks (SD-047) | 6.5 |
| 5 | Issuer per role, and the invited door over this sign-in (SD-034 slice 5b): `Person` from `SignedIn`, `issuer_role`, the join page across the sign-in | 4 | 3 |
| 5a | Verified email stored as contact/invitation metadata, `email_unverified` for shared links, explicit authorized audited `person-link` for unbound pairs only (no email merge, no reassignment, no silent role combination), and standalone recovery documentation | 5 | 2 |
| 6 | Streams and agent turns end at sign-out, expiry, issuer removal, and role revocation; `person-end` (also deleting renewal credentials and attempting best-effort RFC 7009 revocation) and offboarding runbook; tests of 3.8. **Proposed (connected host only, SD-040):** folding the session read with SD-040's removal and digest reads | 4 | 2.5 |
| 7 | The browser test on the local cluster with the test issuer as a process | 4, 5 | 2 |
| 8 | Run B of section 6 (including renewal past one hour and logout confirmation behavior), then this record and the guide updated with its findings | 5, host without Databricks (SD-047), the tenant of run A | 1 |

| Total | Days | With 20 percent |
| --- | --- | --- |
| Slices 0, A and 1 to 8 | 25 | 30 |
| Of which the invited door (slices 5 and 5a), which is G1 on this issuer | 5 | 6 |

The `"issuer"` email setting is counted in slice 4 (half a day), since the first deployment's issuer is expected
to need it.

Slices A, 1, 2 and 3 need no answer from the owner and no Databricks host. Slice 4 and everything after it builds on
the host without Databricks (SD-047). **Proposed (connected host only, SD-038/SD-040):** wiring this source onto the
Databricks-connected container host (SD-038) and folding two-host removal/digest reads and grants (SD-040) is step 5
of SD-047.

**Migrations.** Slice 3 adds a migration to the stores component `identity` (if SD-040's proposed slice 3 also adds
one later, whichever merges first takes the next number; the other renumbers on rebase).

**Not included:** automatic account merging by email (including verified email — never supported); the optional
`linked` release operation (deferred); Databricks-connected host integration (SD-038/SD-040, proposed); Databricks
token exchange (section 1); invited people with UMF tables on Databricks (SD-034 slice 8); automatic cross-issuer
or cross-email identity merging across doors (SD-034 slice 4b; single-`(issuer, subject)` role union across a
tenant's doors is defined in 3.1 and 3.7); offboarding at the identity provider; self-registration.

## 8. Acceptance

- A tampered token, an expired token, a token for another audience, an unpinned algorithm, and a forged identity
  header are each refused by the maintained OIDC/JOSE library verifier (`RS256` pinned; scalar and single-element
  array `aud` accepted; `azp` checked where applicable), and the audit says why (3.5, section 5).
- `POST` sign-out with matching `Origin` invalidates the server session and deletes any encrypted renewal credential
  **before** redirecting; issuer sign-out may follow with RP-initiated logout prompt behavior noted (3.3). The old
  cookie is refused at the next call on any replica, an open stream ends within one heartbeat, and an agent turn at
  its next gate.
- When renewal is enabled, credentials use an externally provisioned key and maintained AEAD construction with key
  version and rotation path, coordinate single-flight renewal per credential generation across replicas before
  issuer calls, store replacements atomically, verify any returned ID token under the renewal ID-token
  contract ([OIDC Core 1.0 §12.2](https://openid.net/specs/openid-connect-core-1_0.html#RefreshTokenResponse): pinned
  algorithm, `iss`, bound `sub`, `aud`, `azp`, `exp`/`nbf`/`iat`, with `nonce` not required and never re-checked
  against the consumed attempt), fail closed on definitive renewal failures (immediately deleting the stored renewal
  credential and `initial_nonce_hash` and ending the session per
  [RFC 9700 §4.14](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14)), refuse only the operation requiring
  fresh provider tokens on transient issuer/network/JWKS outages while keeping the existing session intact until
  expiry, and mark ambiguous rotation generations unretryable across replicas until fresh re-authentication.
  The two-replica rotating fake-issuer cases in section 5 must demonstrate single-flight and no automatic replay of a
  possibly consumed credential. Delete local credentials on sign-out/expiry/replacement/eviction/offboarding/issuer
  removal, fence in-flight completion, and attempt best-effort provider revocation after commit (3.4, 3.5). When disabled, `offline_access` is omitted and tokens are
  dropped.
- Bounded background cleanup ends expired sessions and clears renewal credentials independent of incoming traffic,
  and issuer removal ends sessions and clears renewal credentials immediately across replicas (3.4, 3.8).
- Automatic account merging by email (including verified email) never occurs. Email is used only for contact and
  verified invitation redemption bound to the tenant and exact `(issuer, subject)` (3.6, 3.10).
- `person-link` is explicit, authorized, and audited, binds only unbound pairs (never reassigns a bound pair), never
  silently combines roles, and commits on the standalone host with no staff-host dependency (3.10).
- On the standalone host, within a single tenant one `(issuer, subject)` pair maps to one permanent `person_id` and
  receives the union of active roles granted to that same bound pair / `person_id` across the authoritative shared
  PostgreSQL tables (`sign_in_group_roles` from complete sign-in groups, `sign_in_roster`, and live
  `invitation_admissions`), intersected with `sign_in_issuers.allowed_roles` on every authenticated request across
  replicas; missing or incomplete group claims never grant issuer-managed roles (3.1, 3.4, 3.7).
- Issuer removal, issuer-role revocation, group-mapping revocation, roster removal, and invitation revocation take
  effect on the next authenticated request across all replicas (3.4, 3.7, 3.8).
- A host becomes ready once every configured issuer has been fetched once; a later transient issuer, network, or
  JWKS outage refuses only operations requiring fresh provider tokens (or uncached new sign-ins) for that issuer
  and leaves other configured issuers and existing sessions intact until their own expiry (3.5).
- `person-end` ends every session and admission of one person, clears renewal credentials, and takes effect at the
  next call on every replica (3.8).

## 9. Decisions

**The owner's decision, 2026-12-25 (item 656): encrypted renewal key.** May Batten keep an encrypted key that renews
a person's sign-in? The owner answered: `"Yes, until they sign out or the session ends"`. Section 3.4 specifies the
required behaviors before acceptance: externally provisioned key, maintained AEAD construction with key version and
rotation path, atomic replacement, renewal ID-token verification (OIDC Core §12.2, clearing `initial_nonce_hash`
alongside `encrypted_renewal_key`), fail-closed handling of definitive renewal failures vs. keeping the session
intact during transient issuer/network/JWKS outages, immediate local deletion on session end / sign-out /
offboarding / issuer removal (including bounded background expiry cleanup independent of traffic), and best-effort
provider revocation ([RFC 9700 §4.14](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14),
[RFC 7009](https://www.rfc-editor.org/rfc/rfc7009)). The exact key serialization format is left to implementation.

**Decided in this record:**

- **Exclusive `(issuer, subject)` identity key and no automatic account merging by email (including verified
  email).** `(issuer, subject)` is the only stable identifier
  ([OIDC Core 1.0 §5.7](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability)); no alternative
  tenant-wide claim (such as `oid`) is used as the identity key (3.6, section 6 run A). Email is used solely for
  contact and verified invitation redemption bound to the tenant and exact `(issuer, subject)`. Within a single
  tenant, one `(issuer, subject)` pair maps to one permanent `person_id` and receives the union of active roles
  granted to that same bound pair / `person_id` across the tenant's doors (3.1, 3.7); automatic cross-issuer or
  cross-email identity merging across different `(issuer, subject)` pairs is out of scope and never performed (3.10).
- **Explicit, authorized, audited `person-link` (unbound pairs only).** Never reassigns a bound pair, never silently
  combines roles; the optional `linked` release operation is deferred (3.10).
- **Standalone link recovery vs. connected staff host.** On the standalone host, `person-link` and job recovery have
  no staff-host dependency; staff-host dependency is labeled connected-host-only (3.10).
- **Maintained OIDC or JOSE library for token and key validation.** `RS256` is acceptable for the first supported
  issuers, algorithm pinned, verifying initial sign-in ID tokens under
  [OIDC Core 1.0 §3.1.3.7](https://openid.net/specs/openid-connect-core-1_0.html#IDTokenValidation) (`iss`, scalar
  or single-element array `aud`, `azp` where applicable, `exp`/`nbf`/`iat`, and required `nonce`) and renewal ID
  tokens under
  [OIDC Core 1.0 §12.2](https://openid.net/specs/openid-connect-core-1_0.html#RefreshTokenResponse) (`iss`, bound
  `sub`, `aud`, `azp`, `exp`/`nbf`/`iat`, with `nonce` not required and never re-checked against the consumed
  attempt), with per-issuer startup readiness and outage isolation
  ([RFC 8725 §3.1](https://www.rfc-editor.org/rfc/rfc8725.html#section-3.1)).
- **`POST` sign-out invalidates session and deletes renewal credential before redirecting.** Issuer sign-out may
  follow using registered provider metadata and return URL, noting confirmation prompts when no `id_token_hint` is
  sent ([OIDC RP-Initiated Logout 1.0](https://openid.net/specs/openid-connect-rpinitiated-1_0.html)).
- **Standalone group/roster admission, authoritative shared PostgreSQL state, and role filtering.** Missing or
  incomplete group claims never grant issuer-managed roles; `sign_in_issuers`, `sign_in_group_roles`,
  `sign_in_roster`, and `invitation_admissions` are read directly from PostgreSQL on every authenticated request
  so issuer removal, role revocation, group-mapping revocation, roster removal, and invitation revocation take effect
  on the next authenticated request across all replicas (3.1, 3.4, 3.7, 3.8).
- **Bounded expiry cleanup independent of incoming traffic.** Expired sessions and renewal credentials are cleared
  within a bounded background interval even with zero traffic, and deleted immediately on issuer removal (3.4, 3.8).
- The session bounds are operator settings with defaults of 12 hours idle and 7 days in all. Where people are
  removed at the identity provider and not in batten, the operator sets the maximum to 1 day, and the runbook ends
  the person in batten first (3.2, 3.8).
- Trusting an issuer's email without the `email_verified` claim is an operator setting per issuer, off by default,
  used only for invitation redemption (never merging). It is expected to be needed for the first deployment; turning
  it on for that issuer is the owner's decision once run A confirms the claim is missing (3.2).
- **Proposed (connected host only, SD-038/SD-040):** no roster on the connected container host in the first release
  (3.1).

**Open design questions (not decided by this record):**

- Exact key serialization format for the externally provisioned AEAD renewal key (left to implementation once the
  behaviors of 3.4 are fixed).
- Which OIDC claim(s) carry groups, and whether groups refresh when the renewal credential is used.
- Neutral person-id prefix for people signed in over OpenID Connect (and how it relates to `invited:` on the host
  without Databricks).
- What to name the operator CA bundle setting on the host without Databricks (currently `BATTEN_LAKEBASE_CA_FILE` on
  Databricks hosts).
