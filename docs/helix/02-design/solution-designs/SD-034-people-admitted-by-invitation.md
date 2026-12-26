---
ddx:
  id: SD-034
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
    - id: CONTRACT-024
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: CONTRACT-036
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: SD-031
      kind: informed_by
    - id: SD-033
      kind: informed_by
---

# SD-034: People who are not workspace users, admitted by invitation

**Status**: Proposed. Slice 2 is in [#234](https://github.com/DocumentDrivenDX/batten/pull/234) and slice 3,
the PostgreSQL store, in [#237](https://github.com/DocumentDrivenDX/batten/pull/237). Slice 4, the declaration
and `context.invitations`, is in [#246](https://github.com/DocumentDrivenDX/batten/pull/246), and slice 5a, the
invited door on the Databricks host, and slice 7, the local host with fixture outside people, are described in
CONTRACT-001. Slices 3a and 4b, and so the merge of 5.11 and
whether the fragment survives a first sign-in, are not built. The owner decided on 2026-12-21 to host on Databricks Apps until that proves impossible, with
outside people as guests of the account's identity provider. So:

- **(a) A Databricks App is the design.** The platform signs everybody in, and outside people are users of the
  Databricks account.
- **(b) A batten host outside Databricks Apps is a fallback only**, kept in section 6 with its estimate. It would
  verify sign-ins from identity providers the operator registers; that host and its sign-in are separate requests.

Everything that does not depend on the way of hosting is designed once (section 5). Batten is read at
`501e4d8b`. The part about UMF tables rests on the shared database role with a signed person, SD-035
([#232](https://github.com/DocumentDrivenDX/batten/pull/232)), which is built and released in UMF 0.10.24.

## 1. The question

Some applications serve people outside the platform's directory:

- people at another organization who join by invitation;
- people who join through a link shared with them;
- people who sign in with their own organization's identity provider.

Today batten admits only the people an approved environment lists, and on Databricks also the members of a
workspace group the operator marks with `admit` (SD-022). Both are workspace users.

This design adds a third way in: **an invitation**. An operation the application authorizes creates it, and the
person it names uses it. They then pass the same gate, roles, entitlements and audit as everybody else.

## 2. What each way of hosting allows

### 2.1 (a) A Databricks App

From the Databricks documentation, read on 2026-12-21:

- "You can't make Databricks apps public. Anonymous access and bypassing single sign-on (SSO) are not supported."
  ([permissions](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/permissions))
- Users of the Databricks account with no access to any workspace can be granted `CAN USE` on an app. For outside
  collaborators the page points to identity federation with SCIM and just-in-time provisioning, which creates the
  account user at their first sign-in through the account's single sign-on
  ([JIT](https://docs.databricks.com/aws/en/security/auth/jit)).
- "Access depends on the workspace authentication policy. For example, if PrivateLink is enabled, Databricks might
  fall back to workspace-level authentication. In this case, access is blocked for users who connect through the
  Databricks public endpoint." (same page)
- **On Azure**, "Single sign-on in the form of Microsoft Entra ID-backed login is available in Azure Databricks
  account and workspaces by default" ([Azure authentication](https://learn.microsoft.com/en-us/azure/databricks/security/auth/)).
  No Databricks emailed passcode is documented there. The emailed code an outside person may get is Entra's own
  one-time passcode for guests ([guest passcode](https://learn.microsoft.com/en-us/entra/external-id/one-time-passcode)).
- **On AWS**, where the account has single sign-on, every user signs in through it
  ([SSO](https://docs.databricks.com/aws/en/security/auth/single-sign-on/)). Without it, an account administrator
  can turn on Databricks' own one-time passcode by email
  ([email sign-in](https://docs.databricks.com/aws/en/security/auth/email-login)).
- The app gets the person in `X-Forwarded-Email` and `X-Forwarded-User`, "the user identifier provided by the IdP"
  ([headers](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/http-headers)), and a token only with
  user authorization ([auth](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/auth)).

So, on a Databricks App:

1. **Batten cannot run its own sign-in.** Every request reaches the App through the platform's proxy, already
   signed in by the platform: on Azure through Entra ID, where a guest may sign in with Entra's emailed passcode, and
   on AWS through single sign-on or, without it, Databricks' own emailed passcode. Either way the code comes from the
   platform or the identity provider, not from batten.
2. **An outside person must be a user of the Databricks account.** They need no workspace access.
3. **How they become one is outside batten.** With single sign-on and just-in-time provisioning no Databricks
   administrator acts per person, but somebody must let them sign in to the account's identity provider, for
   example as a guest of it.
4. **Somebody must let them use the App.** With "Only people with access can use", each invited person is stopped
   by Databricks before batten sees the link, and adding each one is a step per person. The workable setting is
   "Anyone in my organization can use" (the `All account users` group), or one group the identity provider fills.
   That brings every account user to batten's gate, which refuses anybody the roster, a group or an invitation does
   not admit.
5. **A workspace with PrivateLink may block account users with no workspace access** altogether.
6. **Removing a person in batten leaves the account user and the guest in place.** Offboarding there is outside
   batten.

**The need is only partly met this way:**

| Need | On a Databricks App |
| --- | --- |
| Client people who join by invitation | Met, once each is a guest of the account's identity provider, and so an account user |
| Members who join by an emailed link | The link admits; it does not sign anybody in. Each member must also be a guest first. For a large or open membership that is the real cost, and batten cannot remove it |
| People from a client's own identity provider | Met only if the account's identity provider federates with the client's, as guests or across tenants. Batten registers nothing |

**What a guest can sign in with.** The owner requires that guests can use personal Microsoft accounts or similar.
From the Entra documentation, read on 2026-12-22, a guest of a workforce tenant can redeem and sign in with:

| Identity | In Entra | In Databricks |
| --- | --- | --- |
| A work account in another Entra tenant | On by default ([identity providers](https://learn.microsoft.com/en-us/entra/external-id/identity-providers)) | Guests are accepted and provisioned just in time; the username is the guest's email ([automatic identity management](https://learn.microsoft.com/en-us/azure/databricks/admin/users-groups/automatic-identity-management)). Not tried |
| A personal Microsoft account (outlook.com, live.com, or a work address registered as one) | On by default, "No further configuration is needed" ([Microsoft account](https://learn.microsoft.com/en-us/entra/external-id/microsoft-account)) | Nothing documented against it. Not tried |
| An emailed one-time passcode | On by default ([one-time passcode](https://learn.microsoft.com/en-us/entra/external-id/one-time-passcode)); codes last 30 minutes, sessions 24 hours | Nothing documented against it. Not tried |
| A Gmail account | Needs an administrator to set up Google federation ([Google](https://learn.microsoft.com/en-us/entra/external-id/google-federation)) | Not tried |
| Another directory by SAML or WS-Fed | Needs an administrator to set up federation per domain ([SAML/WS-Fed](https://learn.microsoft.com/en-us/entra/external-id/direct-federation)) | Not tried |
| Facebook | Not for redeeming invitations | — |

Databricks documents no limit for any of these guest kinds, and says nothing about Apps and guests. Whether each
reaches an App, and what it forwards, is what slice 3a finds out.

**How Databricks names a person, and where that is not one person.** The same page
([automatic identity management](https://learn.microsoft.com/en-us/azure/databricks/admin/users-groups/automatic-identity-management)),
read on 2026-12-22, says:

- "Users created in your tenant: Azure Databricks uses the UPN as the username." A member's username is their user
  principal name, not their mail attribute.
- For guests, "Azure Databricks prefers the email as the username, and falls back to the UPN when the guest object
  has no email."
- "A guest user can sign in with a token that carries a username from their home tenant, while the guest object in
  your tenant has neither a UPN nor an email that equals that username." Such a guest's username, and so the email
  the App is given, may differ from the address they were invited at.
- When two Entra objects have an email equal to the username and neither UPN matches, for example a member and a
  guest with one address, Databricks "matches one of them arbitrarily", and "syncs can flip between the matched
  users over time". The page's advice is "don't keep multiple Microsoft Entra ID objects that share an email."

So one Databricks username is not always one human. That bears on the merge (5.11) and on question 7.

That `X-Forwarded-Email` is the account username is expected, not documented: the headers page says only "the user
email provided by the IdP". Slice 3a confirms it.

### 2.2 (b) The fallback: a host outside Databricks Apps

Only if (a) proves impossible. A separate study describes running the application's batten host on a container
platform, with outside people signing in through an external tenant of an identity provider, and firm staff through
the workforce tenant. That needs batten work that is not in this design:

- a standalone host that does not rely on the Apps proxy;
- a sign-in verifier for several operator-registered OIDC issuers, with a host session;
- a delegated workspace token for staff;
- admission of self-registered people with no invitation, and account deletion.

On such a host the identity provider sends any emailed passcode, and a client's own identity provider is
federated in the external tenant. Batten builds no emailed link of its own. What this design adds there is the
invitation on top of the verified sign-in: it is the same as on Databricks except for who the person is when they
arrive (5.4).

### 2.3 Pages for people who are not signed in

The owner decided that the pages for people who are not signed in stay on Cloudflare: the public site and the
invitation landing page. Only signed-in traffic reaches the Databricks App. An invitation link works across the
split like this:

1. The invitation email links to the landing page on the public site, with the link token in the fragment:
   `<public site>/join#<id>.<secret>`. A browser never sends a fragment to a server, so the secret is in no
   Cloudflare log.
2. The landing page is static. It explains what happens next (sign in through the firm's sign-in, as a guest if
   they are not a member) and its button opens the App at `<app origin>/_batten/join#<id>.<secret>`, copying the
   fragment in the browser.
3. The Apps proxy signs the person in, through guest redemption the first time. A fragment is never sent to the
   proxy, so it is in none of its logs. **Whether the fragment survives that sign-in is not known.** A browser keeps
   a fragment across plain redirects, but a first sign-in is not that: guest redemption, the passcode page and the
   consent screen are pages the person acts on, and a fragment is normally lost there. Slice 3a finds out.
4. The App's join page, served to the signed-in person, reads the fragment and posts it to the join route, which
   does 5.2. Then the page drops the fragment from the address bar.
5. **If the fragment was lost**, the join page, opened with none, tells the person to open the link in their email
   again. The second time they are already signed in, and the fragment arrives. Nothing else is needed.

So the secret never appears in a URL that a server sees, on either side. Any script on the landing page can read
the fragment, so the page loads no third-party script. The landing page belongs to the application's public site,
not to batten, and Cloudflare learns nothing but that the page was opened. Batten owns the link format the page
copies, `<app origin>/_batten/join#<id>.<secret>`, and the App's join page and route behind it; the format changes
only with this design. Before the person can sign in, the firm's tenant must
have them as a guest; whether Entra's own invitation, or a sign-up flow, does that is not batten's (2.1).

## 3. What exists today

Paths are in `packages/batten-local/src/batten/hosting/databricks/`.

- **The roster** (`identity.py`, `ForwardedPeople`): the forwarded email and user id must match an entry of the
  approved environment.
- **Admission by group** (`identity.py`, `_admission.py`; SD-022): somebody off the roster is admitted while the
  workspace's SCIM `Me`, read with their own token, puts them in an admitting group. The login is pinned to the
  workspace user id in the stores schema (component `identity`), each admission writes `identity:admitted`, and
  refusals are one uniform `403` with the reason in the audit record only.
- **What outlives a request asks again** (SD-022 slices 3 and 4): an agent turn at each gate, and a stream at each
  event and each 15-second heartbeat, call `still_admitted`.
- **UMF tables** give each person a database role. The operator adds one with `tables-migrate --add-person`
  (SD-033), keyed by workspace user id, and the host learns of it at its next start.
- **Entitlements** (CONTRACT-035) are UMF records the application writes through its own operations. A person with
  no allow row is refused `not_entitled`.

## 4. What any answer must keep

1. Deny by default. No invitation, no admission.
2. The roster and the admitting groups work as today, and win over an invitation.
3. An admitted person passes the same `Identity.check`, CONTRACT-035 decision and audit as anybody else. A refusal
   looks the same to them.
4. Each person has one permanent id, never reused and never their address. Workspace people keep their workspace
   user id; invited people get an id the host makes, with a prefix no platform id has (the owner's decision).
   Somebody admitted by both kinds of door keeps the first id they were given (5.11).
5. Removing a person or revoking an invitation acts at the next call, and ends streams and agent turns as group
   removal does.
6. An application's code cannot admit somebody the release and the operator did not allow it to.

## 5. Common to both ways

### 5.1 Invitations

An invitation is a host record, not an application record:

| Field | Holds |
| --- | --- |
| `id` | Random, 128 bits. It appears in the audit record |
| `secret_hash` | SHA-256 of the 256-bit secret in the link. The secret itself is never stored |
| `inviter` | The person whose operation created it |
| `email` | The address it is for, or none for a shared link |
| `role` | One role the release declares invitable (5.3) |
| `scope` | One resource, `{kind, id}`, of a kind the release declares (CONTRACT-035) |
| `fields` | The fields the release declares for this role, which the person gives when they join |
| `limit` | 1 for an address, or the use limit of a shared link |
| `expires_at` | Required. At most the operator's ceiling |
| `revoked_at` | Set by revocation, never cleared |

The link carries `<id>.<secret>` in a URL fragment only, so no server logs the secret (2.3). The secret is compared
in constant time against its hash.

### 5.2 Joining

The person opens the link, signed in as the host requires (5.4). The host then, in one step of its store:

1. finds the invitation and checks the secret; a wrong secret looks like no invitation;
2. for a person the roster or an admitting group admits, refuses with `on_roster`, as slices 2 and 3 build and
   test it. Slice 4b replaces that refusal with the merge of 5.11, which attaches the admission to their existing
   id, and changes those tests with it;
3. refuses a subject that was ever admitted with another platform user id, removed admissions included;
4. if this person already joined by this invitation and was not removed, lets them in again; if they were
   removed, refuses;
5. checks revocation, expiry, the address (compared after lowercasing the whole address) and the remaining uses;
6. checks the given fields against the declared ones;
7. records the admission, with the person's permanent id: the one of their user id's earlier admissions, or a new
   `invited:` one.

Then it writes the required audit row `identity:admitted` with the invitation id and the role. If that row cannot be
written, the person is refused. After that the host runs the application's declared `joined` hook as the batch
actor, with the person, the role, the scope and the given fields. That hook writes the CONTRACT-035 allow row for the
scope, with a named action and not `*`, so entitlements stay in the application's records. Until it has, the person
passes the gate and is refused `not_entitled`. A failed hook is retried at the person's next call.

A refusal is the uniform `403`. The reason goes to the audit record only, as SD-022 limits it:
`invitation_unknown`, `on_roster` (until slice 4b), `merge_refused` (from slice 4b), `mismatch`, `removed`, `invitation_revoked`, `invitation_expired`,
`email_mismatch`, `invitation_used`, `fields_invalid`, `audit_unavailable`.

### 5.3 What the release declares and the operator allows

The release declares, under its authorization:

- `invitable`: the roles an invitation may give, each with the roles that may invite into it, the resource kinds it
  may be scoped to, and whether a shared link may give it;
- `joinFields`: per role, the fields a person gives when they join;
- the `joined` hook.

The operator allows it in the approved environment with `access.invitations`:
`{"enabled": true, "maxLifetimeDays": 30, "maxUses": 200}`. Without it no invitation is created or honoured, and
nothing new is read. The start is refused with `access.invitations` and without `audit` and `identity` in the stores
binding, as for admission by group.

An application's operation creates an invitation through `context.invitations.create(...)`. It refuses a role the
caller may not invite into, a scope kind the role is not declared for, a lifetime or use count over the ceiling, and
a caller who is not entitled to the scope (CONTRACT-035, action `invite`). It returns the link once. The application
sends it, for example with `batten.notify`, or shows it. `revoke(id)` and `list(scope)` complete it, and each writes
an audit row.

### 5.4 Who the person is

The store never decides who somebody is. The host gives it a subject, the platform's stable user id and the address
the sign-in vouched for. Then:

- **The permanent id** of an invited person is `invited:<32 hex>`, random, made at their first admission and carried
  by every later one. It is the id the host signs for them in the shared database role (SD-035), and the subject of
  their `owner` rows.
- **Entitlements are decided under the permanent id** for a person only an invitation admits (owner decision,
  2026-12-22): the host asks for their rows by that id, not by the subject they signed in with, on every host, so
  the allow row `joined` writes for them is the one that admits them. Once merging (5.11, slice 4b) links them to a
  workspace id, the surviving id is the subject of their rows. The local and Databricks hosts both decide so.
- **The permanent id follows the platform's user id, not the subject or the address.** The same user id under a new
  subject, for example after a change of address, is the same person and keeps the id. A subject once admitted with
  one user id is refused for any other (`mismatch`), even after removal, so a new holder of an address never gets
  the old holder's id or rows. The store looks admissions up by user id and removes by permanent id.
- **On a Databricks App** the subject is `user:<email>` and the user id is `X-Forwarded-User`. Whether that is a
  stable id of the form the pin holds for an account user with no workspace access, and whether a guest's forwarded
  email equals the invited address, is not known; slice 3a checks both before the door is built.
- **On a host outside Apps** the subject and the user id are the verified issuer and subject, never the address.
  That host's sign-in design says how they are written.

### 5.5 What the host keeps

Two tables in the stores schema, component `identity`, beside SD-022's pins:

- `invitations`, as in 5.1;
- `admitted`: permanent id, subject, user id, role, scope, given fields, invitation id, joined at, removed at.

The App's login may insert rows and set `revoked_at` and `removed_at` once. It cannot delete rows or clear those
columns.

### 5.6 The gate

The doors are asked in order: the roster, the admitting groups, then invitations.

- **One person has one permanent id, whichever door admits them** (question 4, decided: merge). A workspace person
  who opens an invitation, and an invited person who later comes onto the roster or into an admitting group, are
  merged as 5.11 says. They hold the union of the roles of every door that admits them.
- **Somebody else** with live admissions is admitted with the union of their admissions' roles. Roles are global in
  `Identity.check`; "only the invited role on the invited resource" is kept by the allow rows the `joined` hook
  writes for each scope.
- The host reads the person's admissions at most every 60 seconds, the same window as `Me`, and `still_admitted`
  uses the same read, so removal reaches streams and turns as group removal does. A read that fails refuses that
  person only (`admitted_unavailable`).
- `context.person(subject)` in a job answers for invited people from the same table.

### 5.7 Removal

`context.invitations.remove(person, scope)` sets `removed_at` on their live admissions to that scope and writes
`identity:removed`. The person loses the role at their next call, and within 60 seconds on every instance; with no
live admission left they are refused. An open stream ends at its next heartbeat, and an agent turn at its next gate.
Revoking an invitation stops new joins and leaves the people who joined admitted, unless they are removed too.

### 5.8 No workspace token

An invited person never acts with a workspace token, even where the platform forwards one: governed data and model
calls "as the person" are refused `no_platform_token`, before any call. An agent they start must use a model alias
the operator marks for this, which is a separate request.

### 5.9 UMF tables

An invited person needs to read and write UMF rows on their first call. The per-person database roles cannot give
them that without the operator (SD-033), which keys on workspace user ids. So the host refuses to start with
`access.invitations` and UMF tables installed per person. On a shared installation (SD-035) the signed person is the
invited person's permanent id, and the host allows it.

### 5.10 The local host

The local host's people are development identities fixed at `init`. It gains fixture outside people, marked as not
workspace users, who can open invitation links over loopback through the same code and tables. That is where the
browser test runs.

As built (slice 7): an outside person is an entry of `people` with `"outside": true` and an `email`, and no roles or
operations of their own. Like every local person they get a database role at `init`, so the refusal of 5.9 does not
apply to them: no operator is needed. They sign in to a local session and are refused every call until they hold a
live admission; then their roles are those of their admissions, and their operations those the application's
grants give those roles. Invitations stay off unless the application gives `LocalApplication.invitations`, the local
stand-in for `access.invitations`; the store is the identity component in a stores schema of the local cluster,
made at `init`.

### 5.11 One person, one id: merging on a verified email

The owner decided that an invited person who later becomes a workspace person, or the reverse, is one person with
one id, and that the merge key is a verified email address. No invited person is admitted without one.

**Which id survives.** The first permanent id the person was given, and no other is ever signed for them:

- **Workspace first.** A workspace person who opens an invitation joins under their `workspace-user:` id. No
  `invited:` id is made for them.
- **Invitation first.** An invited person whom the roster or an admitting group later admits keeps their `invited:`
  id. The host records their `workspace-user:` id as a link to it and signs the `invited:` id for them, so their
  rows, receipts and audit stay under one id.

Because the second id is never signed, nothing was ever written under it: no history needs moving. The permanent id
is still never reused and is never the address (SD-035, question 1); the email only finds the person to link.

**Where the email comes from, and how it is verified.**

- **For an invitation with an address**, the email the sign-in gives must equal the invited address (5.2). That
  is the check that carries weight. Who delivers the link proves nothing: the application sends it or shows it
  (5.3), and a shown or forwarded link says nothing about a mailbox.
- **For a shared link**, which carries no address, the host must verify the email itself before admitting (question
  6).
- **For the workspace side**, the email is the one the identity provider gives the platform. On a Databricks App that
  is `X-Forwarded-Email`, expected to be the account user's username (2.1, to be confirmed by slice 3a): a member's
  UPN, and a guest's email, or their UPN when the guest object has none. Databricks gives no separate verified flag
  (question 7). On a host outside Apps it is the token's email with the
  issuer's verified claim.

**When the merge happens, and when it is refused.** This is about two doors: the moment one door would admit
somebody whom another door already admitted. The host looks for a person with the same platform user id, then with
the same verified email:

| What it finds at another door | Result |
| --- | --- |
| A person with the same user id and the same email | The same person: merge, if not merged already |
| A person with the same email and another user id | Refused, `merge_refused`, until the operator decides (question 5) |
| A person with the same user id and another email (a change of email) | Refused, `merge_refused`; the operator settles it |
| Nobody | A new person, with the id of the door that admits them |

Within the invited door alone, 5.4 holds as slices 2 and 3 build it: the same user id under a new subject, for
example after a change of address, is the same invited person and keeps the id, because no second door is
involved and nothing is merged.

On a Databricks App the account has one user per username, so a workspace person and a guest with the same
username have the same user id. That does not make them one human: a member's username is the UPN, a guest's is
their email, and when the tenant keeps two objects with one email Databricks matches one of them arbitrarily (2.1).
The merge is safe only where the tenant keeps no two objects that share an email, which question 7 asks the owner
to rely on. Off Apps, where one human can arrive from two issuers with two subjects, the email is what finds the
person.

**How the merge is done.** In one transaction under the application's join lock: write the link `workspace-user:<id>
→ invited:<id>` (or attach the admission to the workspace id), keyed so that a second run finds it and changes
nothing; then the required audit row `identity:merged` with both ids, the door and the invitation if any. If the
audit row cannot be written, nothing commits and the person is refused. A link is never removed by the App's login.

**Why it cannot take over an identity.** The email alone never links: the platform user id must match too, or the
operator must link by hand. Claiming an address in a form, or a new account created with someone's old address,
finds nobody to merge with automatically.

## 6. What depends on the way of hosting

Column (b) is the fallback, recorded so that the common part stays valid for it.

| | (a) Databricks App, the design | (b) Host outside Apps, fallback |
| --- | --- | --- |
| Sign-in | The platform's proxy | Batten's verifier for registered issuers (separate request) |
| Who can be invited | Account users only (2.1) | Anybody an operator-registered issuer verifies |
| Subject and user id | `user:<email>` and `X-Forwarded-User` | The issuer and its subject |
| Operator step | `CAN USE` for all account users or a group the guests are in; guests in the identity provider | Registering the issuers |
| Unknown to check first | The forwarded id and email of a guest (slice 3a) | Covered by that host's own design |
| Removal outside batten | The guest and the account user | The account in the external tenant |

## 7. Dependencies

| On | For | State |
| --- | --- | --- |
| The shared database role with a signed person, SD-035 ([#232](https://github.com/DocumentDrivenDX/batten/pull/232)), and UMF's slices behind it | Invited people with UMF tables (5.9) | Built: UMF 0.10.24 has the shared role and batten serves it on both hosts (SD-035 slices 0 to 6) |
| The account's identity provider and `CAN USE` | Outside people on a Databricks App | Outside batten; the owner chose guests (section 10) |
| Fallback only: a standalone host and a verifier for registered issuers | Outside people on a host outside Apps | Separate requests, not estimated here |
| A model alias for people with no token | Agents started by invited people | A separate request |

UMF itself needs no change for this design. What it needs from UMF comes through the shared role.

## 8. Slices

Working days for one engineer, including tests and review rounds.

| # | Slice | Way | Needs | Days |
| --- | --- | --- | --- | --- |
| 1 | This record | both | — | 1 |
| 2 | Invitation rules and store port, portable, with an in-memory store and a conformance suite (#234) | both | — | 3 |
| 3 | The PostgreSQL store in the stores binding; the App's login cannot delete or clear | both | 2 | 2 |
| 3a | A probe on the dev workspace with one test guest of each kind in 2.1 (personal Microsoft account, one-time passcode, another Entra tenant; Gmail if Google federation is set up): redemption, first visit to an App shared with all account users, the forwarded email and id, and whether the email is the account username, whether `Me` answers, the consent screen, the fragment surviving sign-in, and what a guest who signs in with a home-tenant username is given | (a) | test guests from the owner or an administrator | 1.5 |
| 4 | Declarations and `context.invitations`: `invitable`, `joinFields`, the `joined` hook, `access.invitations`, audit rows, contract text | both | 2 | 5 |
| 4b | Merging (5.11): the link table, lookup by user id then email, the refusals, `identity:merged`, and shared-link email verification if question 6 is answered yes. It replaces the `on_roster` refusal of slices 2 and 3 and changes their tests | both | 3, 4, questions 5 to 7 | 4 |
| 5a | The invited door on the Databricks host: the join route, the gate, `still_admitted`, `context.person`, the binding of `context.invitations`, and the start refused by `check_release` for a declaration the release does not match | (a) | 3, 3a, 4, 4b | 4 |
| 5b | Fallback only: the invited door on a host outside Apps, over its verified sign-in | (b) | 3, 4, that host and its verifier | 3 |
| 6 | Removal ending streams and turns; `no_platform_token` | both | 5a or 5b | 2 |
| 7 | The local host: fixture outside people, the join route, a browser test | both | 3, 4 | 3 |
| 8 | Invited people with UMF tables: lift the refusal of 5.9 | both | 5a or 5b, SD-035 built | 2 |
| 9 | A workspace run of joining and removal with a guest | (a) | 5a, 6 | 2 |

| Total | Days | With 20 percent |
| --- | --- | --- |
| Common (1, 2, 3, 4, 4b, 6, 7, 8) | 22 | 26 |
| Way (a) adds 3a, 5a, 9 | 7.5 | 9 |
| Way (b) adds 5b | 3 | 4 |

So about **35 days for the design, (a)**. The fallback (b) instead of (a) would be 30, or 39 if both were built.
**Not included:** the shared role (SD-035), now built; and, for the fallback,
the host outside Apps and its sign-in verifier, which are separate requests and larger than this design. Slice 5b is
built only if the fallback is taken. Slices 2 and 3 need no owner answer.

Contracts change with the slice that builds each part: CONTRACT-001 (who is admitted), CONTRACT-021 (a job's answer),
CONTRACT-024 (`no_platform_token`) and CONTRACT-035 (action `invite`).

## 9. Acceptance

- An invited address opens the link, signed in as the host requires, and holds only the invited role on the invited
  resource. Another resource is `not_entitled`.
- A second person using a single-use invitation is refused, and the audit says `invitation_used`.
- A person removed while a stream is open sees it end within one heartbeat.
- The audit row of each admission carries the invitation id.
- A person on the roster or in an admitting group is admitted as before; an invitation they open adds its role
  under their existing id.
- An invited person who later comes onto the roster keeps their `invited:` id, and an email that arrives with a new
  user id is refused until the operator links it.
- One person invited to two resources holds both, with one permanent id.
- A host with `access.invitations` and UMF tables installed per person does not start. One on a shared installation does.

## 10. Questions for the owner

**Decided, 2026-12-21:** outside people reach a Databricks App as users of the Databricks account, through the
account's identity provider as guests, and the App lets all account users, or a group the guests are in, use it.
A workspace with PrivateLink may block such people; slice 3a checks the dev workspace with a test guest, which the
owner or the account administrator supplies.

1. **Decided, 2026-12-22: an application's own operation may admit people, by invitation, within the release's and
   the operator's limits.** The release declares which roles can be invited and by whom; the operator turns
   invitations on per deployment, with a ceiling on lifetime and uses; every invitation and admission is audited.
   This sets aside SD-031's recommendation that an application admit nobody. Slice 4 builds it as 5.3 describes.

2. **Decided, 2026-12-22: a link that anybody can use (the shared link) may admit people,** only for roles the
   release marks as allowed for shared links, always with an expiry and a use limit, and audited for each person it
   admits. The operator's ceilings apply. On a Databricks App each person must still be a guest first.
3. **Decided, 2026-12-22: invited people never use a workspace token,** even where the platform forwards one; their
   access comes only from their invitations (5.8).

4. **Decided, 2026-12-22: merge.** An invited person who later becomes a workspace person or joins an admitting
   group, or a workspace person who joins by invitation, is one person with one permanent id. Every invited person
   is tied to a verified email, which is the merge key; no account is made without a verified email. 5.11 is the
   design.

Still open:

5. **When a verified email the host knows arrives with a new platform user id, should the host merge them?** That
   happens when an account is deleted and made again, or when an address passes to somebody else, and the two cannot
   be told apart. **Recommended: refuse until the operator confirms**, with an audited operator command that links
   them; never merge automatically on the email alone. **Decided by the owner, 2026-12-25: merge automatically on
   the verified email.** Recorded in SD-039 section 9, with when a merge is made and refused in SD-039 3.10. On this
   host, which forwarded emails count as verified is question 7.
6. **A shared link carries no address. Should the host send a one-time confirmation link to the signed-in person's
   email, and admit them only when that same signed-in person opens it?** It is the only way the host itself verifies
   the email, as the decision on question 4 asks. **Recommended: yes**, valid 30 minutes, single use, sent through
   the application's notification channel. Without it, a shared link would rely on the identity provider's email
   alone.
7. **On a Databricks App, may the host treat the email the platform forwards as verified by the identity provider?**
   Databricks gives no verified flag. A member's username is their UPN, which the tenant itself assigns; a guest's address is proven when they
   redeem with a one-time code, and by Microsoft or Google for their accounts. **Recommended: yes, for the guest kinds
   slice 3a shows to work**, and refuse a merge for any other. One case makes the forwarded email no proof of who
   signed in: when the tenant keeps two objects with one email, for example a member and a guest, Databricks matches
   one of them arbitrarily (2.1). So the recommendation holds only if the operator keeps no two objects in the
   tenant that share an email, as Databricks advises; batten cannot see that from the App.

Whether batten should build its own emailed link is not a question: on a Databricks App it cannot sign anybody in.
