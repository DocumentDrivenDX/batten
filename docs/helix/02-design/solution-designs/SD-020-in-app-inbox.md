---
ddx:
  id: SD-020
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-022
      kind: informed_by
    - id: CONTRACT-023
      kind: informed_by
    - id: CONTRACT-030
      kind: informed_by
    - id: SD-006
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
---

# SD-020: An in-app inbox

**Status**: Proposed. Nothing in it is built. It recommends that an application keep its inbox in a
table of its own, and that Batten add no inbox. Section 5 keeps the host inbox this record first
proposed, as the alternative.

## 1. The need

The first consumer is UX Builder Studio, for itself and for the apps it builds. A message goes to the
recipient's **Inbox in the app**, where they already work, with no relay. The studio's inbox today is
one PostgreSQL table with these rules:

- a person lists their own messages for one app, newest first, with an unread count, and marks one or
  all of them read;
- a message goes only to someone the app knows: shared with, given a role, in its people record, or a
  past user. Anyone else is refused;
- a repeated key delivers nothing new;
- at most 60 messages an hour to one person from one app;
- a draft's messages, to sample people, stay apart from the live app's;
- resetting a draft or purging an app removes its messages.

## 2. Recommendation: a table the application declares

The application declares a `message` record. The action that sends a message inserts the row beside its
other changes. Multi-row actions (SD-006) are built, so the message exists exactly when the change it
reports does.

| Need | How |
| --- | --- |
| Only the recipient reads it | An access rule on the record: the row's recipient is the signed-in person |
| Mark as read | An action on the person's own rows |
| Only someone the app knows | A precondition against the app's own people and sharing records |
| No duplicates | The action's key and receipt, and a unique send key on the row |
| A limit per person | A precondition that counts recent rows |
| Draft and live apart | Separate stores, or a column where one store holds both |
| Removal | A delete in the action that resets or removes the app |

A tool that builds applications, as the studio does, writes these rules once and puts them in each app
that needs them. An application written by hand writes them itself.

### 2.1 What enforces "only the recipient"

In a prepared release the worker reads every record as one role and returns only the rows the access
rules allow (CONTRACT-035 says so for entitlement rows). So the rule is enforced by the worker's code,
as for every other record of the app, and not by the database. In an application on UMF's native
tables, a row policy enforces it in the database. Entitlements decide a call on one resource, and
don't filter a list, so they aren't what hides a row here.

Presence is not asked: an agent holding the person's token can read their messages, as it can read
their other rows. That is accepted here, because a message says nothing its reader's own access to the
app doesn't already allow.

### 2.2 What it costs

- **The bundled store's bounds.** A prepared release holds at most 1,000 rows in a table and 4 MiB in
  all, and each call reads all of it (CONTRACT-015). An inbox shares that. So the sending action also
  deletes the oldest read messages, and the application sets a small bound, such as 50 a person and 30
  days. An inbox that needs more needs native tables.
- **No nudge.** A bundled app can't declare realtime, so an open page sees a message on its next read:
  after an action, on focus, or on a slow timer.
- **`about` needs a check.** A link to a record reveals that it exists. The sending action names only a
  record the recipient may read, or the page resolves the link when it is opened and shows nothing when
  it is refused.

## 3. What remains for Batten

Nothing is needed for an inbox to work. `batten.notify` stays what CONTRACT-022 says: one-way delivery
to another service, with no ledger holding an address, a subject or a body. An application that also
wants email sends it through a declared channel, with the same key.

Two existing limits would make it better, and neither belongs to this record: realtime in a bundled
app, and the bundled store's bounds.

## 4. Consequence for the first consumer

The studio's inbox can move without waiting for Batten. It holds a `message` record in the studio's
own records, delivered after an app's action commits, by the studio's server as the service identity
that already writes there. When an app runs on its own Batten host, the record moves into the app and
the insert into the app's own transaction.

If the host inbox is chosen instead, that move waits for an accepted CONTRACT-022 amendment and a
build.

## 5. The alternative: a host inbox

A channel kind `inbox` whose backend stores each message for its recipient, read through host routes
for the signed-in person only, with a realtime nudge.

- **For it:** the ceilings, idempotency, directory rule, retention and privacy are written once in the
  host. The rows don't count against the bundled store, and an application's code can't read anyone's
  inbox.
- **Against it:** it makes notify a store of message bodies, which CONTRACT-022 rule 3 rules out. That
  needs an amendment covering retention, erasure and backups. It also adds a store on each host, new
  routes and a sweep, and a message can be lost or repeated when the host stops between the action's
  commit and the delivery.

It becomes the better choice if several applications written by hand need an inbox, or if messages must
be hidden from an application's own code.

## 6. Alternatives not taken

- **Email only.** Many hosts have no relay, and people already work in the app.
- **A queue under messaging (CONTRACT-007).** Queues are for programs, with no per-person reading or
  unread state.

## 7. Open questions

1. **A host inbox, or an application table?** Recommended: an application table, for the reasons in
   sections 2 and 5.
2. **If a host inbox is ever built, may a person delete a message, or only mark it read?** Recommended:
   both. It is their copy.
3. **May a message carry a button?** Recommended: no, only `about`. The page decides what to offer.
4. **When a message goes to the inbox and to email, is that one send?** Recommended: one key for both,
   so a retry repeats neither.
