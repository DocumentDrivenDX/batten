---
ddx:
  id: SD-004
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: SD-003
      kind: derived_from
    - id: CONTRACT-030
      kind: informed_by
---

# SD-004: The reference application, a case tracker

**Status**: Proposed scope. The application does not exist; this fixes what it must do so that
each declarative construct (SD-003) is justified by something it cannot otherwise do.

**Rule**: the reference application is a declaration only. If a feature below needs a line of
code, the feature stays in the list and the missing construct becomes the work item. It is the
acceptance test for the no-code bar: it passes when it runs unchanged on the local host (with
default-allow) and on the Databricks host, and every request it makes shows in the ledger.

## The application

**Case Tracker**: people raise cases (a request, an incident, a task), agents work them, managers
review them. It is deliberately ordinary: most internal tools are this shape.

### Records and CRUD

| Record | Fields | Notes |
| --- | --- | --- |
| Case | title, description, status, priority, due date, requester, assignee, team | Status is owned by the workflow |
| Person | name, email, role | Identity comes from the host, not from this record |
| Team | name | |
| Comment | case, author, body, created | Append-only |
| Checklist item | case, text, done | An editable collection under a case |

Relationships: a case has a requester and an assignee (people) and a team; a person belongs to
teams; a case relates to, or blocks, other cases. Lists filter by status, priority, assignee and
team, sort, and page. Rows are scoped by role: a requester sees their own cases, an agent sees
their team's, a manager sees all.

### Forms

- **Raise a case**: a three-step wizard (what, who, when) with validation and a confirmation.
- **Edit a case**: a grouped form with the checklist as an editable collection.
- **Comment**: an inline form on the case.

### Workflow

`new` → `triage` → `in progress` → `in review` → `resolved` → `closed`, with `reopened` from
resolved or closed. Steps are gated by role: only an agent moves a case to in progress, only a
manager approves `in review` to `resolved`, and a requester may reopen their own. A manager's
rejection returns the case to in progress with a reason. A case past its due date and not
resolved escalates once to its team's manager.

### Chat

An assistant, "Ask the tracker", on every page and on a case:

- answers questions over the cases the person may see ("what is blocked on the payments team?",
  "what did I raise last week?");
- reads through declared operations as that person and never sees a case they cannot;
- may **propose** an action (assign, comment, change status). The person confirms each proposal;
  nothing the model starts changes state unconfirmed.

### Graph

Cases, people and teams are nodes; assigned-to, requested-by, member-of, relates-to and blocks
are edges, kept in step with the records. Two views are declared: "what blocks this case, to any
depth" and "who is carrying the most open work".

### Behavior after a change

- Notify an assignee when a case is assigned to them, and the requester when it is resolved.
- Notify the manager on escalation.
- Publish a realtime update so open lists and cases refresh.
- Record each status change as an append-only history entry.

## What each feature needs

| Feature | Construct | State of it |
| --- | --- | --- |
| CRUD, filters, paging, roles, row scope | UMF model, generated operations | Exists |
| Wizard, grouped form, editable collection | ux-builder semantic forms bound to operations (CONTRACT-005) | Binding proposed; generation from the model unverified |
| Status transitions, role gates, rejection reasons | Workflow | **No engine selected** |
| Escalation after the due date | Workflow timer through the jobs capability | Jobs exist; the timer binding does not |
| Notifications, realtime refresh, history entry | Effects (CONTRACT-030) | Proposed; history entry is a record write, which version 1 excludes |
| Graph kept in step with records | Projection | Not designed |
| "What blocks this", "who is overloaded" | Graph reads as declared operations | Not designed |
| Assistant reads | Conversation with read tools as the caller | Not designed |
| Confirmed proposals | Conversation write tools with confirmation (FR-9) | Not designed |
| Streaming answers | Realtime from a conversation | Realtime exists; the binding does not |

## Gaps this scope exposes

- **Embeddings do not exist.** The model capability is text completion only and the vector
  capability takes vectors the caller supplies. "Find similar cases" is therefore out of scope,
  and an embeddings capability would be a new request.
- **No Databricks providers** for realtime, graph, messaging or the ledger store (SD-002).
  The application cannot run on Databricks until they exist.
- **Effect result model.** The history entry is an effect that writes a record. Version 1 of
  CONTRACT-030 cannot, and it may be better as part of the workflow's own transition record.
- **Attachments** are left out. They need object storage, and the Databricks provider for it
  does not exist; they would be the first stretch item.

## Deliberately out of scope

Similar-case search, attachments, SLA reporting and dashboards, email replies back into cases,
multiple tenants, custom fields defined at runtime, and any import or export. Each is common and
each would hide a gap behind another one.

## Acceptance

1. A reviewer can read the declaration end to end and find no code.
2. It admits on the local host with default-allow and on the Databricks host.
3. Its derived permission requests are listed (the notifications, the graph, the model alias, the
   realtime channels, the jobs) and each is approved in the ledger, not by configuration.
4. Generated suites (PRD FR-47) cover each form, the workflow's every transition and refusal,
   each effect, each projection and each tool the assistant may call, on both hosts.
5. Revoking any one permission stops that behavior on the next call and leaves the rest working.

## Decisions I made, to change if wrong

- A case tracker, not a CRM or a timesheet app: it exercises every part of the bar with the
  fewest domain rules. The time tracker already shows plain CRUD.
- Chat can propose but not act without confirmation, from FR-9, not from a preference.
- The graph is a projection of the records, never a source of truth.
- Similar-case search is out, because embeddings are a capability of their own.
