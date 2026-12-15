---
ddx:
  id: SD-016
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-012
      kind: informed_by
    - id: SD-013
      kind: informed_by
---

# SD-016: Usage records

**Status**: Proposed. Nothing in it is built. The service inventory lists it as a `requested`
capability (`usage-records`, `batten.usage/1`), with this design as its record.

## 1. Why

Batten's audit trail says what each operation did, who asked and how it ended. It is
evidence, and it is complete. It doesn't answer a plainer question: who is using this app,
and how much?

The first consumer is UX Builder Studio, as the host of the apps it builds. For each app it
keeps one row per person, release and day. The row holds **visits** (opening the app, counted
again after half an hour away), **changes** (operations that succeeded and changed
something) and the last time. From those rows it shows:

- people in the last 7 and 30 days, and visits and changes per day;
- how many people are on each release (adoption across release channels);
- for the app's owner, the people by name, newest first;
- in the catalog, how many people used each app this month;
- when anyone last used the app, which decides when an archived app may be purged (SD-015).

Building is not using. Someone previewing a draft is not counted on the app's releases.
Recording never gets in the way: a failure is logged, never raised to the person.

Reading this out of the audit trail would mean scanning evidence that is meant to be written
once and read rarely. Every consumer would also have to define a visit again.

## 2. What does not change

- The audit trail is unchanged. Usage records are not evidence. They may lose a count, and
  they hold no inputs, keys, record ids, addresses, paths or user agents.
- No operation's outcome depends on usage. A call is never slowed or refused because usage
  can't be written.
- Who may read what stays with the host's gates and the operator's settings.

## 3. Design

### 3.1 What the host records

The host already sees every call. It counts, per app, subject, release and UTC day:

| Field | Counted when |
| --- | --- |
| `visits` | the app's page is served to a signed-in subject, or the subject's first call to the app after a gap (default 30 minutes, an operator setting) |
| `changes` | an operation with `mutation: true` ends `succeeded` |
| `last_at` | any of the above |

`release` is the admitted release's number and digest. An app the operator marks as a
**preview** (a studio draft, under SD-013) is counted separately, or not at all
(`preview: separate | none`). Its counts never mix with a release's.

Counting runs off the request path. The host batches increments in memory and writes them
every few seconds, or when a batch is full. A failed write is retried once. Then the batch is
dropped, and a `usage:dropped` counter, which the operator can see, goes up. Rows are
upserts that add, so two host instances never conflict.

### 3.2 Who reads it

**The operator** reads every app's usage on the host's operator surface (SD-013's socket, or
a command). That is how the studio's catalog gets "people this month" for every app.

**An app** may read its own usage through the capability `batten.usage/1`, from a hook:

```text
usage(context).summary(days=30)       -> people_7, people_30, visits, changes, last_at, per day, per release
usage(context).people(limit=100)      -> subject, display name, last_at, visits, changes, release
usage(context).last_used()            -> last_at
```

The app declares the requirement. The operator binds it, and the binding says whether
`people` is allowed (`detail: none | subjects`). With `none`, `people` is refused. A declared
operation's roles still decide who can reach the hook. For the studio, that means only an
app's owner sees the people by name.

### 3.3 Where it lives

| Host | Store |
| --- | --- |
| Local | SQLite beside the host's ledgers, or the PostgreSQL stores schema |
| Databricks | the PostgreSQL stores schema (`batten.postgres.usage`), built from the stores binding |

The table is one row per app, subject, release and day. A retention setting (default 400
days) bounds it. A sweep removes older rows. SD-015's destroy removes an app's rows.

### 3.4 Personal data

A subject id and a display name are personal data. The store keeps no more than §3.1 lists.
The retention setting applies to every row. A subject's rows can be removed on request with
an operator call (`forget_subject`).

## 4. Alternatives considered

- **Count from the audit trail.** It holds every call, but it is evidence, not a fast read. Its
  retention may differ, and a visit isn't an operation.
- **Each app records its own usage.** Every app would need a hook on every operation, and the
  page-served visit isn't visible to an app at all.
- **The consumer counts at its own proxy.** This is what the studio does now. With apps served
  by Batten directly (SD-013), there is no proxy left to count at.

## 5. Slices

1. Counting on the local host, for bundled apps and the host of many apps, with the operator
   read and SQLite. Tests: a visit after the gap counts again; a refused or failed change
   doesn't count; a write failure doesn't touch the call's outcome; a preview isn't counted
   on a release.
2. `batten.usage/1` for hooks (Python first, then the TypeScript capability table), with
   `detail`.
3. The PostgreSQL store and the Databricks host.
4. Retention sweep, `forget_subject`, and removal in SD-015's destroy.

## 6. Depends on

- Nothing for slice 1 on a single bundled app. SD-013 for many apps and preview marking.

## 7. Open questions

1. Should a visit be counted only from the page, so an API client's calls never count as
   visits?
2. Is UTC the right day boundary, or should the operator set a time zone?
3. Should reads that change nothing also be counted, as `reads`?
