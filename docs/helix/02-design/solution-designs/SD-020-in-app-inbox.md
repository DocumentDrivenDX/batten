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
---

# SD-020: An in-app inbox as a notification channel

**Status**: Proposed. Nothing in it is built. The service inventory lists it as a `requested`
capability (`notify-inbox`, `batten.notify.inbox/1`), with this design as its record.

## 1. Why

`batten.notify/1` (CONTRACT-022) sends one-way messages to a person through a channel of kind
`email` or `chat`, using an SMTP or HTTPS backend. It is idempotent by key, held to operator
ceilings, and audited without the body. No backend keeps the message: delivery means handing
it to another service. Conversations, inbound messages and delivery tracking are outside
version 1.

Other parts of the gap are already covered:

- **scheduled runs:** CONTRACT-020 and CONTRACT-021. The cron tick and owner confirmation are
  already listed as remaining work;
- **sending from a declared action:** CONTRACT-030's `notify.send`;
- **staged messages in an action's transaction:** SD-006.

This record covers only the inbox.

The first consumer is UX Builder Studio, as the host of the apps it builds. Every message an
app sends goes to the recipient's **Inbox in the app**, where they already work. An email or
chat channel may be bound too, but the inbox works with no relay at all. The inbox:

- lists the person's own messages for that app, newest first, with an unread count;
- marks one message, or all of them, read;
- shows a message's subject, body, sender and, when the message is about a record, a link to
  it;
- tells an open page that a message arrived;
- keeps a draft's messages (sample people) apart from the live app's, so a preview never
  reaches a real person.

The studio keeps a message's body only in the recipient's inbox. Its record of what was sent
keeps who, which channel and template, and the outcome.

## 2. What does not change

- A channel is still declared by the app and bound by the operator. Sending still goes through
  the send ledger, the ceilings and the directory, and is audited without the body
  (CONTRACT-022 rules 1–5).
- Templates are still `$name` text filled from typed values. The app supplies no raw header
  or markup.
- Draft and live apps are separate apps on SD-013's host, so their inboxes are separate
  without any rule here.

## 3. Design

### 3.1 A channel kind, `inbox`

An app may declare a channel with `kind: "inbox"`. The operator binds it to the host's inbox
backend. The backend implements the same small backend protocol as SMTP and HTTPS. For an
inbox, "deliver" means "store for the recipient".

- **Recipients.** The recipient is an identity the host knows. The directory still decides
  whether that identity is addressable for this app. For the studio, that means someone the
  app is shared with, holds one of its roles, or is in its people record. Anyone else is
  `recipient_refused`. No address is involved.
- **What is stored.** The app, recipient, channel, template, send key, rendered subject and
  body as plain text, the sender (the actor of the sending call), an optional `about` (a
  record id and key, as values, never a URL), the time sent and the time read.
- **Idempotency.** The send ledger's key is the inbox row's key, so a repeated key stores
  nothing new and returns the first receipt.
- **Ceilings.** The channel's per-recipient window and daily cap apply, as for email.

The inbox is the one backend that keeps a body, because keeping it *is* the delivery. The
audit trail still never holds it.

### 3.2 Reading it

These are host routes, beside the session routes, for the signed-in person's own messages
only:

| Route | Answer |
| --- | --- |
| `GET /apps/<slug>/api/inbox?limit=&before=` | the person's messages for this app, newest first, and the unread count |
| `POST /apps/<slug>/api/inbox/read` `{ids?: [...]}` | marks those messages read, or all of them with no ids |

No route reads another person's inbox. That includes an operator's and a hook's: the
capability gives an app's code no read of anyone's inbox. A page shows a body as text, never
as HTML.

### 3.3 A nudge when a message arrives

When a message is stored, the host publishes a small event on the recipient's own realtime
channel (CONTRACT-023, per-user scope): `{app, unread}`, never the message. An open page
fetches the inbox again. Realtime is at most once, so a page also refreshes when it opens.

### 3.4 Keeping and removing

An operator retention setting bounds the inbox: an age (default 180 days) and a count per
recipient and app (default 1,000). A sweep removes the oldest past either limit. SD-015's
destroy removes an app's messages. An operator call removes one person's messages on
request.

### 3.5 Where it lives

| Host | Store |
| --- | --- |
| Local | SQLite, or the PostgreSQL stores schema |
| Databricks | the PostgreSQL stores schema (`batten.postgres.notify`, beside the send ledger) |

## 4. Alternatives considered

- **The app keeps an inbox record and writes it from an action.** That works with records
  today, but every app would rebuild ceilings, idempotency, retention and the directory rule,
  and its own access rules would have to hide each row from everyone but the recipient.
- **Email only.** Many hosts have no relay, and people already work in the app.
- **A general message store under messaging (CONTRACT-007).** Queues are for programs, not
  people. They have no per-person read, unread state or retention by person.

## 5. Slices

1. The `inbox` backend on the local host, the routes and the realtime nudge. Tests: a repeated
   key stores one message; a recipient outside the directory is refused; one person can't read
   another's; the body never appears in audit.
2. Retention, removal on request, and removal in SD-015's destroy.
3. The PostgreSQL store and the Databricks host.

## 6. Depends on

- `batten.notify` and `batten.realtime`, built.
- SD-013 only to keep draft and live inboxes apart by app.

## 7. Open questions

1. Should a person be able to delete their own message, or only mark it read?
2. Should an inbox message also carry a single action, such as "open this record", in a
   declared form the page can show as a button?
3. When an app binds both `inbox` and `email` to one channel id, should one send go to both,
   with one key?
