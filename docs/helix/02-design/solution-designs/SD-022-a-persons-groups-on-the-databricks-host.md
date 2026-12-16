---
ddx:
  id: SD-022
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: batten.databricks-remaining-work
      kind: informed_by
---

# SD-022: A person's groups for a prepared worker, and admission by group, on the Databricks host

**Status**: Proposed. Nothing in it is built. It adds to the group claims of CONTRACT-001 and
covers R11 of the [remaining-work record](../databricks-remaining-work.md).

## 1. Why

A prepared worker decides its rules from the identity the host passes it. The UMF engine reads
`user.groups` from `identity.attributes`. On the local host, the prepared manifest's actors carry
those attributes, fixed at build time. On the Databricks host, `HostedWorkerPostgres` passes
only the roster entry: `{id, key, email, name, roles}`. There are no attributes, so every rule
that names a group is false there.

The host already reads the groups. In `token` mode, `WorkspaceMe` asks the workspace's SCIM `Me`
with the person's own token. The host keeps the group ids beside its verification cache, for 60
seconds. They drive `groupRoles` (#62) and entitlements (CONTRACT-035). They never reach the
worker.

A group also admits nobody. `groupRoles` gives roles only to people already on the roster. Group
admission is R11 in the remaining-work record: recommended, not started, and covered by no pull
request.

The first consumer is UX Builder Studio. Its deployed copy on Databricks Apps is moving its
records onto a Batten host in the same App. Its records rules name groups:

- `group:studio-builders` may build apps and run the organisation;
- an app may be shared with `group:<name>`, which a person types.

Today the studio's own server reads each person's groups from `Me` and checks these itself. On
Batten the worker must see them. Listing every builder on the roster by hand also defeats the
point of the group.

## 2. What does not change

- Groups are read only in `token` mode, from `Me` with the person's own token. A header such as
  `X-Forwarded-Groups` is never read.
- `groupRoles`, keyed by SCIM id, works as it does now. So does the entitlements read.
- Groups are re-read with the verification, every 60 seconds. A failed read refuses the request.
- With neither new setting, nothing changes: no `groups` attribute and no admission by group.
- A batch actor has no groups. A job's question about a person (#144) still answers from the
  pinned roster.

## 3. Design

### 3.1 Which names the worker sees

`Me` gives each group as `{value, display}`: a SCIM id and a display name. Neither suits every
application on its own:

- **SCIM ids** don't change when a group is renamed. But they mean nothing to whoever writes the
  rules, and they differ between workspaces.
- **Display names** are what people type. But an administrator can rename a group, which changes
  who a rule names. Passing all of them also tells the application about every group the person
  is in.

So the operator chooses, with a new optional `groupNames` in the approved environment:

| `groupNames` | The worker sees |
| --- | --- |
| absent | no `groups` attribute (today) |
| `[{"group": "<SCIM id>", "name": "studio-builders"}]` | the `name` of each listed group the person is in. Other groups are not passed |
| `"workspace"` | the display name of every group `Me` reports for the person |

The list form is the default to recommend. It survives renames, keeps the release's rules the
same in every workspace, and reveals no other group. The `workspace` form is for applications
whose people name groups by typing them, as the studio's sharing does.

Rules for each form:

- **List form.** A `name` is a slug of up to 64 characters. Ids and names are each unique. An id
  is the same digit string `groupRoles` takes.
- **`workspace` form.** A display name must be printable and at most 256 bytes; any other is
  left out and counted in audit. More than 1,000 groups is a failed read.

`WorkspaceMe` keeps the display names it already receives. The verification cache holds `{id:
display}`, not ids alone.

### 3.2 Passing them to the worker

`HostedWorkerPostgres._identity_input` adds `attributes.groups`, a sorted list, when
`groupNames` is set:

```json
{"identity": {"id": "...", "key": "...", "email": "...", "name": "...",
              "roles": ["member"], "attributes": {"groups": ["studio-builders"]}},
 "now": "..."}
```

- The groups are the ones read for this request's verification, so the rule and the roles agree.
- The receipt identity adds the groups, as it already does the roles. A retry after a group
  change is a different identity, and is told so.
- The snapshot operation gets the same identity, so what a person sees follows their groups.
- A batch actor gets `"groups": []`.

### 3.3 Admission by group (R11)

A `groupRoles` entry may also say `"admit": true`. A person who is not on the roster is then
admitted when:

1. the deployment is in `token` mode (start is refused otherwise);
2. the forwarded email and user id agree with `Me`'s answer to the forwarded token, as for a
   roster person;
3. their groups, read now, include an admitting group.

Such a person:

- gets the roles their groups grant, and nothing from the roster;
- has subject `user:<email>`, session the forwarded user id, and key the workspace user id, which
  stays the same on every visit;
- stays admitted only while a fresh read keeps them in an admitting group. Removal from the group
  takes effect within the 60-second window.

`access.use` may then be empty, which the host refuses today. The App's own permissions in the
workspace still decide who reaches the App at all. This is a second check, not a replacement.

The worker's `principals` become a view: the roster, plus people admitted by group whose
verification is still fresh. A call from anyone else is refused before the worker runs.

### 3.4 Refusals and audit

| Condition | Answer | Audit reason |
| --- | --- | --- |
| `groupNames` or `admit` without `token` verification | start refused | none |
| Malformed `groupNames` (an id not digits, a duplicate, a bad name) | start refused | none |
| Group read failed | `403 denied` (`unverified`, as today) | `group_read_failed` |
| Off the roster and in no admitting group | `403 denied` | `no_admitting_group` |

The gate's answer stays uniform. The reason goes only to audit. An admission records whether it
came from the roster or from a group, and which group id. It never records the display names.

## 4. What it doesn't do

- Groups on the local host. SD-013 asks whether its shared sign-in should carry them; local
  actors keep the attributes the manifest gives them.
- Groups beyond what `Me` reports, such as account-level or Entra groups.
- Groups for jobs, or for a job's question about a person.
- Group names in governed data, egress or model calls. Those already run as the person.

## 5. Alternatives considered

- **Pass SCIM ids only.** Rules would carry ids that differ per workspace, and people can't type
  them.
- **Always pass display names.** This has a rename hazard and reveals every group, and the
  operator gets no choice.
- **The application reads `Me` itself**, as the studio's server does now. The worker can't make
  that call, and each application would repeat the token handling.
- **Write groups into the roster at deploy time.** They would be stale until the next deploy, and
  removal would not take effect.

## 6. Slices

1. `groupNames` and `attributes.groups` for the hosted worker, with receipts. Tests with a fake
   verifier: a listed group passes its name; an unlisted one passes nothing; `workspace` passes
   display names; a batch actor gets an empty list; a failed read refuses; a removal takes effect
   within the window.
2. Admission by group (R11). Tests: a person in an admitting group and off the roster is admitted
   in `token` mode only; a failed group read refuses; leaving the group ends access within the
   window; the roles come from the group alone.
3. A workspace run with `scripts/workspace_groups.py`, extended for both slices. Its
   `--own-group` form covers a login that can't create groups.

## 7. Open questions

1. Should the `workspace` form take a prefix, such as `studio-`, so it reveals fewer groups?
2. Should a person admitted by group leave a lasting record (first and last seen)? A job's
   question about a person (#144), and SD-021's offboarding sweep, would need one.
3. Should `attributes` later carry anything else from `Me`, such as the display name?
