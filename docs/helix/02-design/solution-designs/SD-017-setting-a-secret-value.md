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
    - id: SD-013
      kind: informed_by
---

# SD-017: A person setting a secret's value

**Status**: Proposed. Nothing in it is built. The service inventory lists it as a `requested`
capability (`secret-entry`, `batten.secrets.entry/1`), with this design as its record.

## 1. Why

CONTRACT-028 lets an app use a credential the host holds. The app names a purpose, and the
operator binds it to a key in a source. Version 1 only reads. A `SecretSource` has
`read(key)`, and "rotation, creation, listing and writing secrets are outside version 1".
Today a value gets into a source only by the operator writing a file or a Databricks secret
scope by hand.

The first consumer is UX Builder Studio. An app it builds declares the secrets its
connections need, by purpose (an API token for a CRM, say). The person building the app puts
each value in from the studio's own page. The studio's server writes it to the host's secret
store, as a file on one machine or a key in a workspace secret scope on Databricks. It can
also clear a value, and the page shows which purposes are set. A value is never sent back,
logged or kept anywhere else.

Moving onto Batten, the value has to reach Batten's source without passing through anything
that keeps data: not an operation's inputs, a receipt, the idempotency ledger, a hook or the
audit trail.

## 2. What does not change

- An app still uses a secret only through `resolve(context, purpose)` (CONTRACT-028), and
  through egress connections that attach it on the host side (CONTRACT-029).
- No API returns a value. There is no read-back of what was set.
- The operator still decides which source holds each purpose, and under which key.
- A TypeScript hook still never holds a value (SD-007).

## 3. Design

### 3.1 What an app declares

An app's `batten.secrets/1` declaration gains one optional field per purpose:

```json
{"purpose": "crm-api", "description": "CRM API token", "entry": {"roles": ["builder"]}}
```

`entry.roles` names the app's roles whose people may set or clear the value. With no
`entry`, only the operator can set it, as today. The declaration only asks. The operator's
binding must also allow entry for that purpose (`entry: true`), or admission refuses it with
`capability_unavailable`.

### 3.2 The routes

These are host routes, beside the session routes, not operations. That keeps a value out of
everything an operation records.

| Route | Body | Answer |
| --- | --- | --- |
| `GET /apps/<slug>/api/secrets` | none | each purpose the person may set: `{purpose, description, set, set_at, set_by}` |
| `PUT /apps/<slug>/api/secrets/<purpose>` | `{"value": "<text>"}` | `{purpose, set: true}` |
| `DELETE /apps/<slug>/api/secrets/<purpose>` | none | `{purpose, set: false}` |

Rules:

1. The person must be signed in and hold one of the purpose's `entry.roles` in this app. The
   check uses the same gate as an operation, at the time of the request.
2. `PUT` and `DELETE` need the exact `Origin` and a JSON body, as mutations do
   (CONTRACT-012). Over anything but loopback, the host requires TLS.
3. A value is UTF-8 text of 1 to 16,384 bytes, stored exactly as sent. Anything else is
   `invalid`, and the answer never echoes it.
4. The request body is never logged, traced or kept in memory past the write. The host turns
   off request-body capture for these routes.
5. `set` is answered by asking the source whether the key exists. `set_at` and `set_by` come
   from the audit trail, not from the source.
6. Each person is limited to a few writes a minute per app.

### 3.3 Sources that can be written

A source that supports entry implements `WritableSecretSource`:

```text
write(key, value) -> None      create or replace
delete(key)       -> None      absent is not an error
exists(key)       -> bool
```

- **File** (`batten.secrets.file`): writes a temporary file at mode `0600` in the source's
  directory, then renames it over the key. Its directory is `0700`. Keys that escape the
  directory are refused, as for `read`.
- **Databricks secret scope** (`batten.secrets.databricks`): `put` and `delete` with the host's
  service principal, which needs `WRITE` on the scope. Batten still imports no Databricks
  library; the operator passes the functions, as for `get`.

A source that can't be written makes a purpose with `entry` refuse at admission.

### 3.4 Many apps, one source

On a host of many apps (SD-013), one source serves every app. The operator's binding gives a
key template, such as `{app}--{purpose}`, so two apps' purposes never share a key. The host
fills it in. The app and the person never see the key.

### 3.5 Permission and audit

- Entry is a permission request in the ledger, `secrets/entry/<purpose>`, credential class,
  with two approvers, as `secrets/use` is (CONTRACT-027). It is checked on every write.
- Audit records `secrets:set:<purpose>` and `secrets:clear:<purpose>` with the person, app and
  outcome. Never the value, its length, its digest or the source key.
- A new value is used from the next `resolve`. Values are never cached past an invocation
  (CONTRACT-028).

## 4. Alternatives considered

- **An operation with the value as an input.** Inputs are kept by the idempotency ledger, the
  receipt and the hook protocol, so the value would land in all three.
- **The operator writes every value.** This is today's rule. It means a person who builds an
  app must ask an operator for each credential, which is what the studio's page removes.
- **A secret manager's own page.** It works only where there is one, and the person would
  have to know the source key, which the app should never learn.

## 5. Slices

1. The declaration field, the routes, and the file source on the local host. Tests: the value
   appears in no log, audit frame, receipt or answer; a person without the role is refused; a
   key that escapes the directory is refused; `set` is true after `PUT` and false after
   `DELETE`.
2. The ledger permission and the write limit.
3. Key templates on the host of many apps (SD-013).
4. The Databricks secret scope.

## 6. Depends on

- Nothing for slice 1. SD-013 for slice 3.

## 7. Open questions

1. Should `GET` also list purposes the person may not set, marked read-only, so the page can
   say who to ask?
2. Is two-approver approval right for entry, when the person entering the value may be the
   app's own builder?
3. Should the host check a value against a declared shape (for example "starts with `sk-`")
   before storing it, or leave that to the connection's first use?
