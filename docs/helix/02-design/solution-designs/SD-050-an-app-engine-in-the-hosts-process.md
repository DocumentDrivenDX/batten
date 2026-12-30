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

**Status**: Proposed. All of section 6 is built with this record, on both hosts. The Databricks host has not
run an engine on a workspace.

**In one sentence:** the operator installs a Python object, the app engine, that says what one call of
an application comes to on the rows Batten read for it; Batten keeps the person, the transaction, the
writes and the receipt.

## 1. The question

[SD-037](SD-037-python-only-backend-with-a-locked-module-set.md) section 3 says a studio app is a
declarative UMF document that the host interprets, and section 5 (item 3) that no host can yet: the
studio's vocabulary (derived values, access, steps, checks) was defined only by its JavaScript, which the
prepared worker ran in Node. The studio now has that engine in Python, held to the same
recorded cases as its JavaScript. This record gives it a place in a host and
removes the worker it replaces.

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
2. **The operator installs the engine; a release never carries it** (SD-037 section 3). On the local host
   the operator's program passes it to `batten.hosting.local.engine.main`. On Databricks it is
   `DatabricksBindings(engine=...)`, passed to `batten.hosting.databricks.__main__.main` or to
   `EmbeddedHost.from_environment`. A host refuses to start a prepared application without an engine.
   Operator commands that run no action do not need one.
3. **There is one release format, and it names no runtime.** The prepared application is
   `umf.app.postgres/1` on both hosts and the local bundle is `batten.bundle/3`: the definition, the
   prepared store, an optional page and optional capabilities, and no code that a host runs. The earlier
   formats are refused, not converted.
4. **A failure says nothing to the caller.** An engine that raises changes nothing, the caller gets
   `effects_rejected`, and the exception goes to the host's log.
5. **Times are UTC.** The host reads rows with the session's time zone set to UTC, so a rule that takes
   the date of a time gives the same answer wherever the database runs.

## 4. What this trusts the engine with

The engine is reviewed operator code in the host's process, like a Python hook, and has the host's
authority. The port gives it no connection, but nothing stops its code from opening one: the import
allow-list of SD-037 section 5 is not built. Python has no permission model to put an engine under, and cannot stop a call that never
returns.

**A hung call does not keep the write lock.** The transaction is idle while the engine works, so PostgreSQL
ends it after 10 seconds (`engine_ms`, under the 20 seconds a write waits for the lock). Writes that were
waiting go through, the host logs which action did not answer, and a late answer is not applied: the caller
gets `unavailable` and may send the call again.

If the engine never returns, its caller gets no answer and the thread stays. It keeps one of the host's four concurrent calls, and an engine that holds Python's
interpreter lock slows or stops the whole host. The remedy is to restart the host, which
[the hosting guide](../../guide/developer/hosting.md) describes.

## 5. Limits

Each call reads every row of every record, at most 1,000 a table and 4 MiB in all. That is enough to
start and too small for an application that gathers rows for years. Reading only the rows a call needs
is a later record; `AppCall.records` would then hold fewer rows, and the port would not change.

## 6. What is built

1. **The port and the local host:** `AppEngine`, `AppEnginePostgres`, the entry point, and local
   re-admission of a changed release (CONTRACT-015 lists the changes it takes).
2. **The Databricks host:** `HostedEnginePostgres` over the deployment's PostgreSQL, with the person from the
   workspace. Tested on a local PostgreSQL only.
3. **The worker is removed:** `AppWorkerPostgres`, `HostedWorkerPostgres`, `worker.mjs`, `batten.nodehook`,
   `.mjs` hooks in a bundle, their options on `batten run`, and the formats that carried them.

An application that still ships a worker stays on the Batten version it has until its rules run in an engine.

## 7. Open questions for the owner

1. **Where does the studio's engine live:** in Batten, in UMF beside its action runtime, or in a
   distribution of its own that the host lock admits by a decision record
   ([ADR-023](../adr/ADR-023-host-module-locks.md), [ADR-024](../adr/ADR-024-the-apps-host-admits-one-application-wheel.md))?
   The port is the same for each.
2. **Should a host with hung calls restart itself?** Section 4 frees the write lock but not the
   thread. On Databricks the host could report itself unhealthy after a number of them.
3. **What reaches a bundled app's `storage` and `directory`?** Its `.mjs` hooks were the only caller on the
   local host. A bundle may still declare both and the host still binds them, but nothing calls them.
