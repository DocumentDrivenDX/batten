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

**Status**: Proposed. Nothing in it is built. It has five questions for the owner (section 9), and
slices 4 onward wait for their answers. Batten is read at `501e4d8b`. Its UMF tables part waits for
the shared database role with a signed person, which the owner paused on 2026-12-18 and has since
agreed to resume; that is a separate design and is not repeated here.

## 1. The question

Some applications serve people outside the platform's directory: people at another organization
who join by invitation, people who join through a link shared with them, and people who sign in
with their own organization's identity provider. Today batten admits only the people an approved
environment lists, and on Databricks also the members of a workspace group the operator marks with
`admit` (SD-022). Both are workspace users.

This design adds a third way in, next to those two: **an invitation**, created by an operation the
application authorizes, and used by the person it names. They then pass the same gate, roles,
entitlements and audit as everybody else.

## 2. What the platform allows

This decides the shape of the design, so it comes first. From the Databricks documentation on app
permissions and app authorization, read on 2026-12-21:

- "You can't make Databricks apps public. Anonymous access and bypassing single sign-on (SSO) are
  not supported."
  ([permissions](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/permissions))
- Users of the Databricks account who have no access to any workspace can be granted `CAN USE` on
  an app. For outside collaborators the documentation suggests identity federation with SCIM and
  just-in-time provisioning, "to onboard users through your identity provider without granting full
  workspace access". Users provisioned that way "must still authenticate through your
  organization's identity provider".
  ([permissions](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/permissions))
- The app gets the signed-in person in `X-Forwarded-Email` and `X-Forwarded-User`, and a token
  only under user authorization, which is in preview and needs a scope the person consents to.
  ([auth](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/auth),
  [headers](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/http-headers))

So, on a Databricks App:

1. **Batten cannot run its own sign-in.** Every request reaches the App through the platform's
   proxy, already signed in through the account's identity provider. An emailed one-time link or
   an OIDC provider of another organization cannot replace that step.
2. **A person who is not a workspace user can still use the App,** if they are a user of the
   Databricks account. That is the only kind of outside person a Databricks App can serve.
3. **How someone becomes an account user is outside batten:** the account's identity provider, and
   whoever manages it, decide. With just-in-time provisioning it needs no Databricks administrator
   per person, but the person must be able to sign in to that identity provider, for example as a
   guest of it.
4. **Such a person has no use for a workspace token.** They can reach no workspace data, and the
   documentation does not say whether they get a token at all.

Batten's own sign-in, by an emailed link or a registered OIDC provider, is therefore possible only on
a host that is not behind the Apps proxy. The local development host is one, and it is loopback
only. Whether a deployed host outside the proxy is wanted is question 2.

## 3. What exists today

Paths are in `packages/batten-local/src/batten/hosting/databricks/`.

- **The roster** (`identity.py`, `ForwardedPeople`): the forwarded email and user id must match an
  entry of the approved environment. Roles come from the entry, and from `groupRoles` in `token`
  verification.
- **Admission by group** (`identity.py`, `_admission.py`; SD-022): somebody off the roster is
  admitted while the workspace's SCIM `Me`, read with their own token, puts them in an admitting
  group. The login is pinned to the workspace user id in the stores schema (component `identity`),
  each admission writes `identity:admitted`, and refusals are one uniform `403` with the reason in
  the audit record only. `Me` needs a token that the workspace accepts, which an account user with
  no workspace access may not have.
- **What outlives a request asks again** (SD-022 slices 3 and 4): an agent turn at each gate, and
  a stream at each event and each 15-second heartbeat, call `still_admitted`.
- **UMF tables** give each person a database role. The operator adds one with
  `tables-migrate --add-person` (SD-033), keyed by workspace user id, and the host learns of it at
  its next start.
- **Entitlements** (CONTRACT-035) are UMF records the application writes through its own
  operations. A person with no allow row is refused `not_entitled`.
- **`batten.notify`** sends email through operator-approved channels.

## 4. What any answer must keep

1. Deny by default. No invitation, no admission.
2. The roster and the admitting groups work as today, and win over an invitation.
3. An admitted person passes the same `Identity.check`, CONTRACT-035 decision and audit as any
   other. A refusal looks the same to them.
4. Two people never share a subject. A person who comes back is the same person only when the
   platform's stable id for them is the same.
5. Removing a person or revoking an invitation acts at the next call, and ends streams and agent
   turns as group removal does.
6. An application's code cannot admit somebody the release and the operator did not allow it to.

## 5. The design

### 5.1 Invitations

An invitation is a host record, not an application record. It holds:

| Field | Holds |
| --- | --- |
| `id` | Random, 128 bits. It appears in the audit record |
| `secret_hash` | SHA-256 of the 256-bit secret in the link. The secret itself is never stored |
| `inviter` | The subject and user id of the person whose operation created it |
| `email` | The address it is for, or none for a multiple-use invitation |
| `role` | One role the release declares invitable (5.3) |
| `scope` | One resource, `{kind, id}`, of a kind the release declares (CONTRACT-035) |
| `fields` | Names of the fields the release declares for this role, which the person gives when they join |
| `uses` | `single`, or `multiple` with a limit |
| `expires_at` | Required. At most the operator's ceiling |
| `revoked_at` | Set by revocation, never cleared |

The link is `<app origin>/_batten/join/<id>.<secret>`. The secret is compared in constant time
against its hash.

### 5.2 Joining

The person opens the link. On Databricks the proxy has already signed them in, so the host knows
their forwarded email and user id. The host then, in one transaction in the stores schema:

1. finds the invitation by id and checks the secret, the expiry, revocation and remaining uses;
2. for an invitation with an `email`, checks that the signed-in email equals it, compared after
   lowercasing the whole address;
3. refuses a person on the roster (they already have their roles), and a login that is pinned to
   another user id (SD-022);
4. pins the login to the user id, as SD-022 does, so a later holder of the same login is another
   person;
5. writes the admission row (5.5) and counts the use;
6. writes the required audit row `identity:admitted` with the invitation id and the role. If it
   cannot be written, nothing commits and the person is refused.

Then the host runs the application's declared `joined` hook as the batch actor, with the person,
the role, the scope and the given fields. That hook writes the CONTRACT-035 allow row for the scope,
so entitlements stay in the application's records, as today. Until it has, the person passes the
gate and is refused `not_entitled`. A failed hook is retried at the person's next call.

A refusal is the uniform `403`. The reason (`invitation_unknown`, `invitation_expired`,
`invitation_used`, `invitation_revoked`, `email_mismatch`, `on_roster`, `mismatch`,
`audit_unavailable`) goes to the audit record only, as SD-022 limits it.

**A second use of a single-use invitation** by the same person is not an error: they are already
admitted, and the link takes them in. By anybody else it is `invitation_used`.

### 5.3 What the release declares and the operator allows

The release declares, under its authorization:

- `invitable`: the roles an invitation may give, each with the roles that may invite into it and
  the resource kinds it may be scoped to, and whether a multiple-use invitation may give it;
- `joinFields`: per role, the fields a person gives when they join (name and type, at most a few);
- the `joined` hook.

The operator allows it in the approved environment with `access.invitations`:
`{"enabled": true, "maxLifetimeDays": 30, "maxUses": 200}`. Without it no invitation is created or
honoured, and nothing new is read. The start is refused with `access.invitations` and without
`audit` and `identity` in the stores binding, as for admission by group.

An application's operation creates an invitation through `context.invitations.create(...)`, which
refuses a role the caller may not invite into, a scope kind the role is not declared for, a lifetime
over the ceiling, and a caller who is not entitled to the scope (CONTRACT-035, action `invite`). It
returns the link once. The application sends it, for example with `batten.notify`, or shows it.
`context.invitations.revoke(id)` and `list(scope)` complete it. Each writes an audit row.

### 5.4 Who the person is

On Databricks an invited person is a user of the account. Their subject is `user:<email>` and their
key is `account-user:<user id>`, so their form is the roster's and a workspace group's, and the
user id keeps them apart: the platform never gives two people one user id. A workspace user who
opens an invitation is admitted by it like anybody else, unless the roster has them.

They are admitted on the forwarded headers and the pin, not on `Me`. `Me` with the token of a
person who has no workspace access is not known to answer; slice 9 checks it.

On a host with batten's own sign-in (question 2), the subject would be `person:<id>`, an id the host
makes at first sign-in, with the email address or the OIDC issuer and subject bound to it. That
prefix is never `user:`, so it cannot collide with a workspace person.

### 5.5 What the host keeps

Three tables in the stores schema, component `identity`, beside SD-022's pins:

- `invitations`, as in 5.1;
- `admitted`: subject, user id, role, scope, invitation id, joined at, removed at;
- `invitation_uses`: invitation id, subject, at. It lets a multiple-use invitation be counted and
  audited.

The App's login may insert rows and set `revoked_at` and `removed_at` once. It cannot delete rows or
clear those columns.

### 5.6 The gate

`DatabricksPersonIdentities` gains the invited door after the roster and the admitting groups:

- a person off the roster, in no admitting group, whose `(subject, user id)` has an `admitted` row
  that is not removed, is admitted with that row's role;
- the host reads the row at most every 60 seconds per person, the same window as `Me`, and
  `still_admitted` uses the same read, so removal reaches streams and turns as group removal does;
- a row that cannot be read refuses that person only (`admitted_unavailable`).

`context.person(subject)` in a job answers for invited people from the same table.

### 5.7 Removal

`context.invitations.remove(subject, scope)` sets `removed_at` and writes `identity:removed`. The
person is refused at their next call, and within 60 seconds on every instance. An open stream ends at
its next heartbeat, and an agent turn at its next gate. Revoking an invitation stops new joins and
leaves the people who joined admitted, unless they are removed too.

### 5.8 No workspace token

An invited person never acts with a workspace token, even where the platform forwards one: governed
data and model calls "as the person" are refused `no_platform_token`, before any call. An agent they
start must use a model alias the operator marks for this, which is a separate design.

### 5.9 UMF tables

An invited person needs to read and write UMF rows on their first call. The per-person database
roles cannot give them that without the operator (SD-033), and SD-033 keys on workspace user ids.
So:

- **until the shared role with a signed person is built**, the host refuses to start with
  `access.invitations` and UMF tables;
- **after it**, the signed person is the invited person's subject and user id, as for anybody else,
  and nothing here changes.

### 5.10 The local host

The local host's people are development identities fixed at `init`. It gains fixture outside
people, marked as not workspace users, who can open invitation links over loopback through the
same code (5.2 to 5.7) and the same tables in its PostgreSQL. That is where the browser test runs.

### 5.11 Batten's own sign-in

Only if question 2 is answered yes. In outline: an emailed one-time link (15 minutes, single use,
hashed, sent through `batten.notify`) and per-organization OIDC providers the operator registers
(authorization code with PKCE, the issuer and subject as the binding, the email only to match an
invitation), both ending in a host session cookie (`HttpOnly`, `Secure`, `SameSite=Lax`, a row per
session so removal acts at the next call). It would need a host that is not behind the Apps proxy,
and that host does not exist.

## 6. Dependencies

| On | For | State |
| --- | --- | --- |
| The shared database role with a signed person (UMF and batten) | Invited people with UMF tables (5.9) | UMF slice 1 merged; UMF slices 2 to 5 and 7, a UMF release, then batten's part |
| The account's identity provider | Outside people becoming account users on Databricks | Outside batten (question 1) |
| A model alias for people with no token | Agents started by invited people | A separate request |
| The Databricks identity directory provider | Names instead of ids for invited people | On the roadmap; not needed to join |

UMF itself needs no change for this design. What it needs from UMF comes through the shared role:
`owner` rules compare the signed person, and `via` and `related` compose as CONTRACT-087 of UMF
says. The `memberOf` and `memberOfRole` rules come in a later UMF slice than `owner`, so an
application whose rows are shared by group waits for that slice.

## 7. Slices

Estimates are working days for one engineer, including tests and review rounds.

| # | Slice | Needs | Days |
| --- | --- | --- | --- |
| 1 | This record | — | 1 |
| 2 | Invitation rules and store port, portable: the records, creation limits, joining as a pure decision, revocation, removal, an in-memory store and a conformance suite | — | 3 |
| 3 | The PostgreSQL store in the stores binding, with the App's login unable to delete or clear | 2 | 2 |
| 4 | Declarations and `context.invitations`: `invitable`, `joinFields`, the `joined` hook, `access.invitations`, the audit rows | 2, questions 3 and 4 | 4 |
| 5 | The invited door on the Databricks host: the join route, the gate, `still_admitted`, `context.person`, the refusals | 3, 4, question 1 | 4 |
| 6 | Removal ending streams and turns; `no_platform_token` | 5 | 2 |
| 7 | The local host: fixture outside people, the join route, a browser test | 3, 4 | 3 |
| 8 | Invited people with UMF tables: lift the refusal of 5.9 | 5, the shared role | 2 |
| 9 | A workspace run with an account user who has no workspace access: the forwarded headers and user id they arrive with, whether `Me` answers, joining, removal | 5, 6, a test account user | 2 |
| | **Total** | | **23** |
| 10 | Batten's own sign-in: emailed link and sessions | question 2 | 5 |
| 11 | Per-organization OIDC providers | 10 | 5 |

With 20 percent for what is not known yet, about 28 days, and 40 with slices 10 and 11. Slices 2 and 3
need no owner answer. Slices 4 to 7 can follow each other or run in two pairs.

Contracts change with the slice that builds each part: CONTRACT-001 (who is admitted), CONTRACT-021
(a job's answer), CONTRACT-024 (`no_platform_token`) and CONTRACT-035 (action `invite`).

## 8. Acceptance

- An invited address opens the link, signs in as the platform requires, and holds only the invited
  role on the invited resource. Another resource is `not_entitled`.
- A second person using a single-use invitation is refused, and the audit says `invitation_used`.
- A person removed while a stream is open sees it end within one heartbeat.
- The audit row of each admission carries the invitation id.
- A person on the roster or in an admitting group is admitted as before, and an invitation changes
  nothing for them.
- A host with `access.invitations` and UMF tables does not start, until slice 8.

## 9. Questions for the owner

1. **On Databricks, an outside person must first be a user of the firm's Databricks account.** The
   App cannot be public and cannot run its own sign-in; everyone signs in through the account's
   identity provider. An outside person can be one without any workspace access, and with
   just-in-time provisioning no Databricks administrator acts per person, but somebody must let them
   sign in to that identity provider, for example by making them a guest of it. Is that acceptable
   as the way outside people reach a Databricks App? **Recommended: yes**, and ask whoever runs the
   identity provider whether guests can be invited without a ticket per person. The alternative is a
   front door outside Databricks, which the separate study of public Apps may or may not allow.
2. **Should batten build its own sign-in now, by emailed link and by each organization's OIDC
   provider?** **Recommended: not now.** No host that batten deploys can use it: a Databricks App
   signs people in itself. Build slices 10 and 11 when a host outside the Apps proxy exists.
3. **May an application's own operation admit people, by invitation?** SD-031 recommended not, so
   that a fault in an application is no way past the gate. **Recommended: yes, within limits**: the
   release declares which roles can be invited and by whom, the operator turns it on per
   deployment with a ceiling on lifetime and uses, and every invitation and admission is audited.
4. **May a link that anybody can use (the shared link) admit people?** **Recommended: yes, only for
   roles the release marks for it, always with an expiry and a use limit**, and each person who joins
   is audited with the invitation id. On Databricks they must still be account users.
5. **Should invited people always be treated as having no workspace token, even if the platform
   forwards one?** **Recommended: yes.** Their access then never depends on workspace rights they
   might have elsewhere, and the refusal is the same on every host.
