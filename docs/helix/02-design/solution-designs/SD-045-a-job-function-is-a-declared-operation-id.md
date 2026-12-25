---
ddx:
  id: SD-045
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: CONTRACT-020
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: ADR-018
      kind: informed_by
---

# SD-045: A job's function is a declared operation id

**Status**: Proposed. The change is built in the same pull request, which does not merge until
the owner accepts this record.

## 1. What was found

A job's or schedule's `function` had to match `[a-z][a-z0-9-]{0,62}`, the same pattern as its
`id`. This held in both normative schemas (`background-runs.schema.json` and
`scheduled-jobs.schema.json`) and in both parsers (`parse_jobs` and `parse_schedules` in
`batten.jobs`).

Operation ids are not held to that pattern:
- a release with its own operations takes `[a-zA-Z][a-zA-Z0-9_.-]{0,63}`;
- the tests use ids such as `submit_request`.

So an operation whose id holds an underscore could not be named as a job or schedule function.
The settings raised `invalid_request` on the local host and "invalid jobs declaration" on the
Databricks host. No record gives a reason for the pattern on `function`. It came in with the
schemas on 2026-12-10.

An application that embeds batten needs exactly this and nothing more. Its scheduled refresh is a
declared job operation with an underscore in its id, fired with `{}` as the batch actor, and it
reads what it needs at run time.

## 2. What `function` denotes

On both hosts, `function` is the id of an operation the application declares.

- **Local host.** The supervisor invokes it as that operation, as the job subject's batch
  identity (`hosting/local/_jobs.py`). Until this change the local host did not check at load that
  the function is a declared operation. A function the application does not declare failed when it
  ran, or its schedule was suspended at firing.
- **Databricks host.** At load the deployment refuses a function the application does not declare
  (`_deployment.py:parse_plan`). For a release that declares its own operations, it also refuses
  one not marked `job: true` (`_check_functions`).
  - The function travels as a job parameter. It is invoked as that operation inside the job, and it
    enters the idempotency key as `sha256(function:run_key)`.
  - The Databricks job name is `<prefix>.job.<id>` or `<prefix>.schedule.<id>`, and the task key
    is `run`. The function is in neither.
- **The permission ledger** names the grant `jobs/run-as/<function>` (CONTRACT-027). The ledger's
  key pattern ends in `[^\s]+`.

## 3. Decisions

1. **`function` follows the operation id.** Its one shape rule is that it holds no whitespace
   (`^\S+$`), because the ledger key above carries it. Nothing downstream needs a length bound or a
   narrower character set, so there is none. The platform's own limits on a job parameter's value
   still apply on Databricks. It does not reuse the bundle's operation id pattern
   (`[a-zA-Z][a-zA-Z0-9_.-]{0,63}`): that pattern covers only a release with its own operations, a
   UMF release's operation ids come from its document, and the load check already pins `function`
   to an id the application declares, so a second pattern could only refuse a declared operation.
2. **Both hosts check at load that the function is a declared operation, with the same message**:
   "job function is not an application operation: <names>".
   - The Databricks host already did.
   - The local host now does when it builds its jobs (`LocalJobs`). This is a change in behaviour.
3. **Marked as a job operation.** The `job: true` mark exists only in a release that declares its
   own operations, and only the Databricks host loads such a release.
   - There it stays required.
   - A release built from a UMF document carries no mark, on either host. There the job subject's
     or the service principal's grant is the gate, rechecked at firing (CONTRACT-020 rule 4).
   - This record adds no mark.
4. **`id` keeps `[a-z][a-z0-9-]{0,62}`**, because it forms the Databricks job name.
5. **Every declaration valid today stays valid.** The pattern only widens, so the schemas keep
   their version. The one narrowing is decision 2 on the local host: a declaration naming an
   operation the application does not declare is now refused at start. Such a declaration could
   never run.

Fixed inputs on a schedule were considered and left out, because that application creates the
records its scheduled work runs over while a release is installed, so inputs fixed in the release
would not serve it, and no other application needs them.

## 4. What changes

- `background-runs.schema.json` and `scheduled-jobs.schema.json`: the `function` pattern.
- CONTRACT-020 and CONTRACT-021: one paragraph each on what `function` denotes.
- `batten.jobs`: the `function` check in `parse_jobs` and `parse_schedules`.
- The local host: the load-time check in `LocalJobs`.
- The jobs guide: one sentence.
- Tests on both hosts. One Databricks test asserted that an own-operations release could not
  name `close_request` as a job function; it now asserts that the release loads.

No public name changes.

## 5. The owner's question

May a job's or schedule's `function` be any declared operation id, including one with
underscores, with the local host now refusing at start a function the application does not
declare?
