---
ddx:
  id: SD-030
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-033
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: ADR-022
      kind: informed_by
    - id: SD-010
      kind: informed_by
---

# SD-030: The cost of an agent turn's permission gates

**Status**: Options D and F are built. The owner agreed to G, H and I on 2026-12-17. Tether 0.4.1 has
them, and batten pins 0.4.2: [#113](https://github.com/DocumentDrivenDX/tether/issues/113) (G),
[#114](https://github.com/DocumentDrivenDX/tether/issues/114) (H) and
[#115](https://github.com/DocumentDrivenDX/tether/issues/115) (I). H is the smaller form of section
4.3: one statement in each transaction in place of three, so Tether's rule is unchanged. The row of a
read-back carries the number of messages and their positions. The result is not yet measured on Lakebase.
A, B and E are not built, and C is how it already works. "Today" and the counts below are from before D and F. The measurements ran on local PostgreSQL 18 with a scripted model. The figures for Lakebase are estimates and say so.

## 1. Why

A rehearsal ran an agent turn over two short documents as a Databricks App on Lakebase. After an
allowed answer could be reused for one second (#169, #171), the turn took about 14 s in a new session
and 21 s as the third question. The model took 6 to 7 s of it.

Most of the rest was permission gates, one after another, about 70 ms apart: 82 in the new session
and 162 as the third question. Each gate has an audit row, so the report inferred, without profiling,
that writing the row was most of the 70 ms.

**It is not.** The turn does not wait for that row. It waits for Tether's own journal:

- Tether commits each gate's decision to its session journal before it goes on. That takes 33 round
  trips to the database, in two transactions.
- A gate for a stored message then reads that message, in a third transaction: 40 round trips.
- batten's decision takes 0.01 ms. Its audit row is queued and written behind the turn.

So batching audit rows saves almost nothing. Fewer round trips, or fewer gates, save seconds.

## 2. The gates of a turn

Tether 0.4.0 asks, and batten's `BattenPolicy` answers. The turn measured here has one held resource,
three model calls, two tool calls of one document each, and an answer streamed in 20 pieces. Each
question leaves six stored messages, which every later question reads back.

| Gate (action) | Asked when | 1st question | 2nd | 3rd |
| --- | --- | --- | --- | --- |
| Read-back (`read_session`) | a model step loads every stored message | 10 | 34 | 58 |
| Read-back again (`read_session`) | Tether loads them all twice more in each step: after planning the context, and just before the request is sent | 18 | 54 | 90 |
| Read-back (`read_session`) | the turn collects its own messages for its result | 6 | 6 | 6 |
| Read-back (`read_session`) | a tool call reads the proposal it came from | 2 | 2 | 2 |
| Text piece (`read_session`) | each piece of text the model streams, before the next is read | 20 | 20 | 20 |
| Model step (`read_session`) | three in each step, beside the read-backs | 9 | 9 | 9 |
| Model call (`call_model`) | three in each step | 9 | 9 | 9 |
| Tool call (`call_tool`) | each tool call | 2 | 2 | 2 |
| Turn start (`read_session`) | the turn is accepted, and its first step begins | 2 | 2 | 2 |
| **In the turn** | | **78** | **138** | **198** |
| Outside the turn (`read_session`) | `send` asks 2, and the read of the result 3 and 2 for each of its messages | 17 | 17 | 17 |

- A stored message costs ten gates in a later turn of three model steps: three in each step, and one
  as the first step begins. The rehearsal's extra 80 gates are what eight earlier messages would add.
- Of the 78, 38 fall inside the model calls. That is also the rehearsal's number (82 less 44). The 20
  pieces of text were chosen to match it.
- A gate outside the turn writes no journal entry. It takes 0.07 ms, or one decision.
- A follower's stream asks two to four gates for each event, also without a journal entry. It did not
  slow the turn. From Tether 0.4.2 a replayed event asks one gate on a session stream and two on an
  owner-wide stream (#199).
- batten's own check at dispatch is not a Tether gate. It decides the held resource and the record the
  call names, every time.
- Other turns also ask `approve`, `resume`, `retrieve`, `resolve_effect`, `transition_spec`,
  `link_history` and `read_call_payload`. This one asks none of them.

**Repeated questions.** The 78 gates ask three different questions, by person, session, action and
resource. `read_session` for the one session is asked 67 times, `call_model` for the one alias 9 times
and `call_tool` for the one tool twice. In the third question the first of these is asked 187 times.

## 3. Where one gate's time goes

### 3.1 On local PostgreSQL

Medians, with the 10th to 90th percentile in brackets. The database is PostgreSQL 18.7 on a Unix socket
with `fsync` and `synchronous_commit` on, where a round trip takes about 0.01 ms.

| Part | Gate (630 measured) | Gate and message (1,440 measured) | Round trips |
| --- | --- | --- | --- |
| batten's policy, with the reused entitlement answer | 0.01 ms | 0.01 ms | 0 |
| Tether: append the decision to the journal | 1.94 ms [1.74–2.16] | 1.83 ms [1.67–2.05] | 22 |
| Tether: renew the session's lease | 1.14 ms [1.02–1.30] | 1.11 ms [1.01–1.26] | 11 |
| Tether: read the message | – | 0.95 ms [0.87–1.07] | 7 |
| Tether: rebuild the session's view in memory | 0.16 ms | 0.17 ms | 0 |
| **Whole gate** | **3.48 ms** [3.13–3.90] | **4.40 ms** [4.03–4.90] | **33 / 40** |

Two costs repeat in each of those transactions:

- **Tether's check of its schema**: 3 round trips. 1.2 ms of a gate locally, and 1.7 ms with a message.
- **batten's check that the pooled connection is alive**: 1 round trip.

Getting a connection is otherwise free. One turn runs its gates in order and never waits for the pool.

**The audit row** takes 0.36 ms [0.31–0.43] and 5 round trips, behind the turn. With no audit table and
no audit file at all, the turns took 0.1 s less (section 3.2).

**Other journal commits.** The turn has 19 that are not gates, such as a model attempt or a tool
result. Each costs what a gate costs, so whatever makes a commit cheaper helps them too.

### 3.2 With a network between

A relay on the same Unix socket delayed each round trip by a fixed time. A gate's time then grows in a
straight line:

| One round trip | Gate | Gate and message |
| --- | --- | --- |
| 0.01 ms | 3.5 ms | 4.4 ms |
| 0.60 ms | 22 ms | 27 ms |
| 1.09 ms | 39 ms | 47 ms |
| 1.60 ms | 56 ms | 68 ms |
| 2.14 ms | 72 ms | 88 ms |

At 1.83 ms the turn's gates average 70 ms, as in the rehearsal. The rest of this document uses that
setting.

**This is an estimate.** The rehearsal measured the 70 ms between gates, not a round trip. Local
PostgreSQL cannot say how the 70 ms divides between the network, Lakebase's commit and a busy 1 CU
database. If commits are slower there, each round trip is faster, and a change that removes whole
transactions saves more than one that removes round trips. The relay also has no jitter.

A resource lookup is cheap here and about 80 ms in the rehearsal. The reuse of #169 and #171 already
limits those lookups, and this design leaves them alone.

## 4. Options

"Saves" is the median of two to four replayed turns at 1.83 ms a round trip, for the first and the third
question. Counts did not vary between runs. Without a change the turns took 7.7 s and 17.1 s, with no
time for the model. Each change was tried as a patch outside the repository, not as product code. The savings do
not simply add up; section 5 has the combinations.

| | Option | 1st | 3rd | Rule changed | Tether release |
| --- | --- | --- | --- | --- | --- |
| A | Decide read-backs once per turn | 0 s | 0 s | CONTRACT-035 | no |
| B | One audit row for a batch of read-backs | under 0.1 s | under 0.1 s | CONTRACT-033 | no |
| C | Do not wait for an allowed read-back's audit row | 0 s | 0 s | none; already so | no |
| D | Check a pooled connection only after it has been idle | 0.5 s | 1.2 s | none | no |
| E | Keep a message that was read for the rest of the turn | 0.3 s | 1.5 s | none | no |
| F | Join text that arrives while a gate runs | 0.3 to 0.8 s | about the same | none | no |
| G | Tether renews the lease inside the append | 2.0 s | 4.4 s | none | **yes** |
| H | Tether checks its schema once per connection | 1.5 s | 3.7 s | Tether's CONTRACT-007 | **yes** |
| I | Tether asks one gate for one read-back of the session | 1.4 s | 9.1 s | CONTRACT-033 and CONTRACT-035; see below | **yes** |

### 4.1 Options that save almost nothing

**A. Decide once per turn, or once per turn and message.** The decision is already reused for a second
and takes 0.01 ms. Tether commits its journal entry whatever batten answers. A turn
would also go on answering, up to its next tool call, after the person lost access, for no gain.

**B. One audit row for a batch.** It would cut the third question's audit rows from 240 to about 100. That is a
reason to do it for storage, or to make the log easier to read. It is not a reason of speed. Option I
gives the same reduction without a second rule for what a row stands for.

**C. Write without waiting.** This is how it works today. CONTRACT-033 already says that a host which dies
loses the rows that wait. What is lost is batten's copy: Tether's journal still holds each of a turn's
decisions, committed before the turn went on. A follower's stream is different. Its row is required, and
no option here touches it.

### 4.2 What batten can do alone

**D. Check a connection only after it has been idle.** `batten.tether`'s pool asks the server whether a
connection is alive each time it is taken, so two or three times for each gate. It would ask only if the
connection had been idle for more than a few seconds. *Given up:* a connection that broke within those
seconds fails the operation that takes it, instead of being replaced. The check cannot rule that out
today either. A dedicated connection for each turn would save the same and hold a connection while
the model thinks.

*Built*, with a limit of five seconds since the connection was last taken. Less is given up than
proposed: within the five seconds the pool looks at the local socket, without a round trip, so a
connection that the server ended is still replaced. Only a peer that vanished without closing is missed.

**E. Keep a message for the rest of the turn.** Each stored message is read from the database ten times in
a later turn. Stored messages never change, and Tether compares each with the digest in its journal.
batten would wrap the history it hands to Tether (`ProvidedStorage.history`) and keep what one turn has
read until that turn ends. Every gate is still asked and recorded first. *Given up:* a stored message that
is damaged or deleted during a turn is noticed at the next turn.

**F. Join text that arrives while a gate runs.** Tether asks a gate for each piece of text and reads the
next piece only afterwards. When the model is faster than the gate, the answer falls behind.
`AliasModel` would read ahead into a bounded queue and hand over everything that waits as one piece. It
never waits for more text, so the first piece is as early as before. It saved 0.8 s with a piece every
20 ms, and 0.3 s with one every 50 ms. *Given up:* text appears in fewer, larger pieces. A follower still
has one required row for each event sent; there are fewer events.

*Built*, with at most 64 items read ahead and 1,000 characters in a joined piece. The provider's receipt
waits for the text before it, so the journal keeps its order.

**Pipelining or one transaction for several rows** is not open to batten. The statements are Tether's,
and each reads its answer before the next. Putting the connection in psycopg's pipeline mode made Tether
refuse its own write (`projection_publish_missing`).

### 4.3 What needs Tether

These were requests to Tether's maintainers. All three are in Tether 0.4.1, H in its smaller form.

**G. Renew the lease inside the append.** `TurnHandle._append` commits the entries and then renews the
lease in a second transaction of 11 round trips. The append already updates the session's row and checks
the lease three times, so it could set the new expiry itself. Tether also renews the lease on a timer
while a turn runs.

**H. Check the schema once per connection.** `DatabaseRoot._transaction` compares the store's tables and
revision with what it expects in every transaction, although opening the store did so already. The same
check (`schema.inspect`) also compares the store's identity (`namespace`), the server's durability
settings (`fsync`, `full_page_writes`, `synchronous_commit`) and its version. *Given up:* a change to
any of these under a running host is noticed later: a schema altered or replaced, a durability setting
turned off, or a server upgraded. *Rule:* Tether's CONTRACT-007 asks for the durability settings at every
transaction, so Tether has to change that sentence. If it will not, one statement in place of three
would save two of the three round trips and keep the rule.

**I. One gate for one read-back.** A model step loads the whole session three times and asks a gate
before each message. The gate is in `Governance.read` (`engine/governance.py`), which loads one message.
Three loops call it for each message: `Governance.messages` beside it, `capture`
(`engine/context/sources.py`) for a model step, and `visible_messages` (`engine/run.py`) for the turn's
own messages at its end. They could ask one gate before each load, read the messages with one query,
and record one entry that names how many messages it covers and the first and last position. The gates
of a turn then no longer grow with the conversation: about 55 in each of the three questions, where
there are 78, 138 and 198 now.

- *Given up:* a separate record for each message read, and the chance to stop between two messages of
  one load. After each load in a model step Tether asks another gate before anything is sent to the model.
  After the load that collects the turn's own messages at its end it asks none.
- *Rules:* a refusal still ends the turn and is never reused, and batten still records every gate
  Tether asks. But one row then stands for several messages. The owner agreed to it (question 1), and
  CONTRACT-033 and CONTRACT-035 now say what such a row means and when it is allowed.
- *In batten:* the row must carry the number and the positions, so Tether's audit record has to
  carry them. Today it does not, and batten would drop them. Batten cannot build the rest alone,
  because Tether asks and commits the gates.

## 5. Recommendation

Do this in order:

1. **In batten, D and F (built).** Both are small, change no rule and wait for nobody.
2. **Ask Tether for G and H (asked: [#113](https://github.com/DocumentDrivenDX/tether/issues/113), [#114](https://github.com/DocumentDrivenDX/tether/issues/114)).**
   G changes only what a commit costs. H also changes how often the schema is checked.
3. **Ask Tether for I (asked: [#115](https://github.com/DocumentDrivenDX/tether/issues/115))**, after G and
   H. It is the only option that stops the growth with the conversation.
4. **Keep E in reserve.** Build it only if I is refused or far off, because I makes most of it unnecessary.

The turns were replayed again with a model that thinks for one second in each of its three calls and
then streams a piece every 20 ms:

| | 1st question | 2nd | 3rd |
| --- | --- | --- | --- |
| Today | 10.8 s | 15.5 s | 20.1 s |
| Step 1 (D, F) | 9.6 s | 13.9 s | 18.3 s |
| D, E and F, without Tether | 9.2 s | 12.9 s | 16.7 s |
| G and H alone | 7.7 s | 10.4 s | 13.1 s |
| Steps 1 to 3 (D, F, G, H, I) | 6.4 s | 6.8 s | 7.2 s |

Estimated for the rehearsal's turns, taking its third question (162 gates) as lying between the second
and third here:

| | New session, 14 s | Third question, 21 s |
| --- | --- | --- |
| Step 1 | saves about 1.2 s | about 1.7 s |
| Steps 1 to 3 | saves about 4.4 s | about 10.4 s |

Step 1 as built took 9.6, 14.0 and 18.3 s in the same replay. A rehearsal on Lakebase should confirm the saving, and count gates and round
trips so that section 3.2 need not stay an estimate.

## 6. Questions for the owner

The owner answered questions 1 and 2 on 2026-12-17.

1. **May one recorded check stand for one read-back of the session, with the number of messages and
   their range, in place of one check for each message?** Answered yes. The same question about the same
   session is asked up to 187 times in one turn, and the repeats tell a reader nothing new. Access is
   still checked before each load, and again after each load in a model step.
2. **Should batten ask Tether for G, H and I?** Answered yes, and asked as separate requests, G and H
   first: [#113](https://github.com/DocumentDrivenDX/tether/issues/113),
   [#114](https://github.com/DocumentDrivenDX/tether/issues/114) and
   [#115](https://github.com/DocumentDrivenDX/tether/issues/115). Most of the saving is there, and batten
   cannot get it alone.
3. **Should batten build D and F now, without waiting?** Answered yes, and built.
4. **Should allowed read-backs stay as one audit row each until then?** Recommended: yes. Batching them in
   batten saves no noticeable time, and would be a second scheme to remove when Tether has option I.
