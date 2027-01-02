---
ddx:
  id: SD-050
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: SD-006
      kind: informed_by
    - id: SD-037
      kind: informed_by
    - id: ADR-023
      kind: informed_by
    - id: ADR-024
      kind: informed_by
---

# SD-050: An app engine in the host's process

**Status**: Proposed. Slice 1 (section 6) is built with this record, on the local host only.

**In one sentence:** the operator installs a Python object, the app engine, that says what one call of
an application comes to on the rows Batten read for it; Batten keeps the person, the transaction, the
writes and the receipt.

## 1. The question

[SD-037](SD-037-python-only-backend-with-a-locked-module-set.md) section 3 says a studio app is a
declarative UMF document that the host interprets, and section 5 (item 3) that no host can yet: the
studio's vocabulary (derived values, access, steps, checks) is defined only by its JavaScript, which the
transitional prepared worker runs in Node. The studio now has that engine in Python, held to the same
recorded cases as its JavaScript. This record gives it a place in a host.

[SD-006](SD-006-multirow-actions-and-transactional-messages.md) keeps several row changes and staged
messages in one transaction under one receipt, and leaves open whether UMF's Python executor or
Batten's existing Python does it. Here it is Batten's existing Python.

## 2. Why the table port does not serve this

`examples/studio-records` shows an application over UMF tables with Python operations. It fits an
application whose rules are row rules. A studio app's actions need two things it does not give:

- **One transaction for the decision and every change.** Each table command commits by itself. "At most
  eight hours a day" is checked on rows that another call can change before the write, and an action
  that submits a week and locks its entries can stop half way.
- **No way to a table except through an action.** Table grants let a person call the table commands
  directly, past the application's own rules.

## 3. The design

```mermaid
sequenceDiagram
  participant B as Caller
  participant H as Batten host
  participant E as App engine
  participant P as PostgreSQL
  B->>H: operation, inputs, key
  H->>H: the person, and may their roles call it
  H->>P: begin SERIALIZABLE, find the receipt
  H->>P: read the records
  H->>E: AppCall (person, inputs, rows, time)
  E-->>H: AppAnswer (outcome, effects, messages)
  H->>H: check the answer against the release
  H->>P: apply all of it, write the receipt, commit
  H-->>B: outcome
```

`batten.umf_postgres.local.app_engine` holds the port:

```python
class AppEngine(Protocol):
    def answer(self, call: AppCall) -> AppAnswer: ...
```

1. **The engine decides and Batten acts.** It is given values, not a connection, and returns the row
   changes and messages of SD-006 section 3, in the shapes and under the limits that already hold. This
   adds nothing to that protocol. An answer that names an undeclared record, field or channel changes
   nothing.
2. **The operator installs the engine; a release never carries it** (SD-037 section 3). The operator's
   program passes it to `batten.hosting.local.engine.main`. A bundle without `worker.mjs` is refused by
   the plain `batten run`, and a bundle with one is refused by an engine host.
3. **The transaction code is shared, not copied.** `AppPostgres` is what `AppWorkerPostgres` was, less
   its Node call. `AppWorkerPostgres` keeps that call and behaves as before, so removing the worker is
   removing that class.
4. **A failure says nothing to the caller.** An engine that raises changes nothing, the caller gets
   `effects_rejected`, and the exception goes to the host's log.
5. **Times are UTC.** The host reads rows with the session's time zone set to UTC, so a rule that takes
   the date of a time gives the same answer wherever the database runs.

## 4. What this trusts the engine with

The engine is reviewed operator code in the host's process, like a Python hook, and has the host's
authority. The port gives it no connection, but nothing stops its code from opening one: the import
allow-list of SD-037 section 5 is not built. The Node worker ran under Node's permission model and a
20-second limit. An engine has no such permission model, and Python cannot stop a call that never returns.

**A hung call does not keep the write lock.** The transaction is idle while the engine works, so PostgreSQL
ends it after 10 seconds (`engine_ms`, under the 20 seconds a write waits for the lock). Writes that were
waiting go through, the host logs which action did not answer, and a late answer is not applied: the caller
gets `unavailable` and may send the call again.

If the engine never returns, its caller gets no answer and the thread stays. It keeps one of the host's four concurrent calls, and an engine that holds Python's
interpreter lock slows or stops the whole host. The remedy is to restart the host, which
[the hosting guide](../../guide/developer/hosting.md) describes.

## 5. Limits kept from the worker

Each call reads every row of every record, at most 1,000 a table and 4 MiB in all. That is enough to
start and too small for an application that gathers rows for years. Reading only the rows a call needs
is a later record; `AppCall.records` would then hold fewer rows, and the port would not change.

## 6. Slices

1. **Built with this record:** the port, `AppEnginePostgres`, the local host's entry point, and local
   re-admission of a changed release (CONTRACT-015 lists the changes it takes), which works as it does for a worker release.
2. **The Databricks host.** The deployment names the engine as it names a hook, the person comes from the
   workspace, and the engine's distribution is in the host lock by a decision record
   ([ADR-023](../adr/ADR-023-host-module-locks.md), [ADR-024](../adr/ADR-024-the-apps-host-admits-one-application-wheel.md)).
3. **Remove the prepared worker,** once no application needs it.

## 7. Open questions for the owner

1. **Where does the studio's engine live:** in Batten, in UMF beside its action runtime, or in a
   distribution of its own that the lock admits? The port is the same for each.
2. **The profile name.** Slice 1 reads `umf.app.local-postgres/2`, which SD-006 retires with the worker.
   Does an engine release keep that prepared format or get one of its own? Proposed: keep it until slice 3,
   then rename it. A store does not record the name, only the release's digest and its tables, so a release
   under a new name with the same tables and receipts re-admits like any other.
3. **Should a host with a hung call restart itself in slice 2?** Section 4 frees the write lock but not the
   thread. On Databricks the host could report itself unhealthy after a number of them.
