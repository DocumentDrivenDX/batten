---
ddx:
  id: SD-017
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-028
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-012
      kind: informed_by
    - id: CONTRACT-037
      kind: informed_by
---

# SD-017: A person setting a secret's value

**Status**: Proposed. Nothing in it is built. It adds to `batten.secrets/1` (question 2); the
service inventory lists it as a gap of `secrets`.

## 1. Why

CONTRACT-028 lets an app use a credential the host holds. The app names a purpose, and the
operator binds it to a key in a source. Version 1 only reads: a `SecretSource` has `read(key)`,
and "rotation, creation, listing and writing secrets are outside version 1". So a value gets
into a source only when the operator writes a file or a Databricks secret scope by hand.

The first consumer is UX Builder Studio. An app it builds declares, by purpose, the secrets its
connections need (an API token for a CRM, say). The person building the app enters each value on
the studio's own page, which shows which purposes are set and can clear one.

The value has to reach Batten's source without passing through anything that keeps data: not an
operation's inputs, a receipt, the idempotency ledger, a hook or the audit trail.

## 2. What does not change

- An app still uses a secret only through `resolve(context, purpose)` (CONTRACT-028), and
  through egress connections that attach it on the host side (CONTRACT-029).
- No API returns a value, not even to the person who set it.
- The operator still decides which source holds each purpose, and under which key.
- A TypeScript hook still never holds a value (SD-007).

## 3. Design

### 3.1 What an app declares, and what the operator allows

An app's `batten.secrets/1` declaration gains one optional field per purpose:

```json
{"purpose": "crm-api", "description": "CRM API token", "entry": {"roles": ["builder"]}}
```

`entry.roles` names the app's roles whose people may set or clear the value. With no `entry`,
only the operator can set it, as today. A host that does not know the field refuses the release
(`invalid_requirement`), so an older host never ignores it.

The declaration only asks. The operator's binding for that purpose must also say how entry is
allowed:

| Binding `entry` | Meaning |
| --- | --- |
| absent | Not allowed. Admission refuses the release with `capability_unavailable` |
| `"presence"` | Each write needs a passkey assertion (§3.3). The host must have a presence verifier, or it refuses to start |
| `"bearer-accepted"` | The operator accepts that whoever holds the person's credential can write (§3.3). Refused on a host that has a presence verifier |

### 3.2 The routes

These are host routes under the app's base path, beside the session routes. They are not
operations, which keeps a value out of everything an operation records.

| Route | Body | Answer |
| --- | --- | --- |
| `GET api/secrets` | none | each purpose the person may set: `{purpose, description, set}` |
| `PUT api/secrets/<purpose>` | `{"value": "<text>", "presence"?: {…}}` | `{purpose, set: true}` |
| `DELETE api/secrets/<purpose>` | `{"presence"?: {…}}` | `{purpose, set: false}` |

1. **The gate.** For each purpose with `entry`, the host reserves two operation ids,
   `batten.secrets.set/<purpose>` and `batten.secrets.clear/<purpose>`. At admission it adds them
   to the release's grant map with `entry.roles`, and refuses a release that declares an
   operation under `batten.secrets.`. A route asks `Identity.check(actor, <reserved id>)` on each
   request, so an unlisted role is refused by the rule that covers every operation (CONTRACT-035
   rule 7). `GET` lists the purposes whose set check passes. No operation route, agent tool or MCP
   catalog can name a reserved id, because none is a declared operation.
2. The actor must be an undelegated `person`. A service, batch or companion actor is refused.
3. `PUT` and `DELETE` need the exact `Origin` and a JSON body, as mutations do (CONTRACT-012).
   Over anything but loopback, the host requires TLS.
4. A value is UTF-8 text of 1 to 16,384 bytes with no line break at its end, stored exactly as
   sent. (The file source drops line breaks at the end when it reads, so such a value would not
   come back the same.) Anything else is `invalid`, and the answer never echoes it.
5. The request body is never logged, traced or kept past the write.
6. `set` is answered by asking the source whether the key exists. Nothing says who set it or
   when: that is in the audit trail, which is the operator's.
7. Each person is limited to a few writes a minute per app.

### 3.3 A person, not a credential

A browser request and a token request reach the Databricks host with the same headers (SD-036
section 2). So a role check alone lets an agent that holds a person's token replace a
connection's credential with one for an account the agent controls, and the app then sends its
data there.

With `"presence"`, a write needs a passkey assertion (CONTRACT-037). The reserved ids are
person-only. The page asks `POST api/presence/challenge` for the reserved id with
`{"purpose": "<slug>"}` as its inputs. The write route builds the same call and gives it to
`PresenceVerifier.verify`. An assertion is therefore good for one write, by that person, in that
session, for that app, purpose and action (set or clear), within 120 seconds. The app needs no
person-only operation of its own.

The assertion does not cover the value. CONTRACT-037 records a digest of the inputs in the audit
trail, and a digest of a short secret can be guessed. The page must therefore ask for the
challenge only on the person's own click, as SD-036 section 3.5 already requires.

No shipped host has a presence verifier today (SD-036 slices 3 to 5). Until one does,
`"bearer-accepted"` is the only form a host can offer, and an operator who does not accept that
risk keeps writing values by hand. The permission request shows the approvers which form is
bound.

### 3.4 Sources that can be written

A source that supports entry implements `WritableSecretSource`, which adds to `read`:

```text
write(key, value) -> None      create or replace
delete(key)       -> None      absent is not an error
exists(key)       -> bool
```

- **File** (`batten.secrets.file`): writes a temporary file at mode `0600` in the source's
  directory, which must be `0700`, then renames it over the key. Keys that escape the directory
  are refused, as for `read`.
- **Databricks secret scope** (`batten.secrets.databricks`): `put` and `delete` with the host's
  service principal. Databricks grants `WRITE` on a whole scope, never on one key, so entry needs
  **a scope of its own**. The host refuses to start if that scope also holds a purpose without
  `entry`. The operator's own keys stay in a scope the principal can only read. Batten still
  imports no Databricks library; the operator passes the functions, as for `get`.
- **Cloudflare** has no write. A source that can't be written makes admission refuse a purpose
  with `entry`.

One source may serve several apps. The operator's bindings give each app's purposes their own
keys, and two bindings that share a writable key refuse the start. Neither the app nor the person
sees a key.

### 3.5 Permission and audit

- Entry is a ledger request, `secrets/entry/<purpose>`, credential class, two approvers, as
  `secrets/use` is (CONTRACT-027). Its params are the purpose, the roles and the bound form. It
  is checked on every write, so revoking it stops the next one.
- Each write records `secrets:set:<purpose>` or `secrets:clear:<purpose>` with the person, the
  app, the outcome and, with presence, the passkey facts of CONTRACT-037. It never records the
  value, its length, its digest or the source key.
- The first audit row is required and is written before the source is touched. If it can't be
  written, nothing is changed (`audit_unavailable`). Refusals are recorded too.
- A new value is used from the next `resolve`. Values are not cached past an invocation
  (CONTRACT-028).

## 4. Alternatives considered

- **An operation with the value as an input.** Inputs are kept by the idempotency ledger, the
  receipt and the hook protocol, so the value would land in all three.
- **The operator writes every value.** This is today's rule. A person who builds an app must ask
  an operator for each credential, which is what the studio's page removes.
- **A secret manager's own page.** It works only where there is one, and the person would have to
  know the source key, which the app should never learn.

## 5. Slices

1. The declaration field, the binding forms, the reserved ids, the routes, the audit rows, the
   write limit and the file source on the local host. Tests:
   - the value appears in no log, audit frame, receipt or answer;
   - a person without the role, and a service or batch actor, are refused;
   - with a verifier: no assertion, one for another purpose, one for clear used to set, and a
     spent one are each refused;
   - a key that escapes the directory is refused, and a failed audit row changes nothing;
   - `set` is true after `PUT` and false after `DELETE`.
2. The ledger request.
3. The Databricks secret scope. With `"presence"` it waits for presence on that host (SD-036
   slices 3 to 5).

Slice 1 depends on nothing unmerged. When it is built, CONTRACT-028 gains the `entry` field, the
routes and the writable source, and CONTRACT-037 rule 9 gains the reserved ids its challenge
route accepts.

## 6. Open questions

1. **Does setting a secret need a present person where the host has a verifier?** Recommended:
   yes, with no way to turn it off there. Where there is none, the operator accepts the risk by
   name (`"bearer-accepted"`) or keeps writing values by hand.
2. **Is this a new capability or an addition to `batten.secrets/1`?** Recommended: an addition.
   It is one more field on the same declared purpose, with the same binding, key and source, and
   an app's client gains nothing. A second capability would have to repeat the purpose list and
   keep the two in step. CONTRACT-028 puts writing outside version 1, so its text must change,
   but the change is additive and keeps the major version.
3. **Should `GET` also list purposes the person may not set, so the page can say who to ask?**
   Recommended: no. The app already knows its own purposes and roles and can say so itself.
4. **Are two approvers right, when the person entering the value may be the app's own builder?**
   Recommended: yes. They approve the right to enter a value, not each value, and the builder is
   not a second pair of eyes on their own request.
5. **Should the host check a value against a declared shape, such as "starts with `sk-`"?**
   Recommended: no. The host would have to learn credential formats, and the connection's first
   use already shows a wrong value.
