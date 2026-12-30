<!-- helix:publish audience=developer page=hosting-identity kind=explanation voice=onboarding budget=1800 reviewed=2026-12-30/evaluator-hosting-1/2c81f9ae5b0ab128 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:feca230e4c1703db -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:ee1218586757a09d -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->
<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->

# Identity on Databricks
The deployed Databricks host takes the signed-in person from the headers Databricks Apps
forwards and checks them against the deployment's roster. A person may invoke an operation
only when they hold a role that the application declares for that action (`authorization` of
kind `roles`). An action with a `policy` authorization is left to the hosted worker. An
action that declares no `authorization` is refused for everyone, also as a job function.

The service principal is admitted only as the batch actor, for declared job functions. A person's
forwarded access token is held for the one request and handed to governed data for that
person's own call only; a batch actor gets none.

Set `BATTEN_IDENTITY_VERIFICATION` to
`headers` (trust the proxy) or `token` (the workspace confirms the token belongs to the
person). Every refusal is the same 403; the audit log records `identity:refused` with a reason
class and never a header value or the token.

In `token` mode a person's workspace groups can grant roles. The environment's optional
`groupRoles` maps a group's SCIM id to declared roles (`[{"group": "123456789012345",
"roles": ["admin"]}]`). The groups come from the workspace's `Me` answer to the person's own
token, and are re-read at most every 60 seconds. Without `admit` (below) a group never admits a person
who is not in the roster.

If the read fails the request is refused. A group header from a client is ignored,
and `groupRoles` without `token` verification is refused at start.

The `Me` read now has a
64 KiB cap (was 4 KiB), a 5 s total deadline and a stricter parse (a malformed `groups` list
fails verification). These apply to every `token`-mode deployment, including the approval
app. The effective roles (roster plus group-granted) reach the hosted worker's identity
input, its receipts and `/session`, so a `policy` authorization sees them. A receipt
records the roles held at the call, so a retry after a group change is a different identity.

On the Databricks hosts `/session` answers `actor` with `id`, `name`, `email` and `roles`, and
`attributes` when `groupNames` is set; nothing else is sent. A person's `key` is not sent.

## Let the worker see a person's groups

A prepared worker's rules read `user.groups`. Set `groupNames` in the operator's identity map
(beside `groupRoles`) and the host passes the person's groups to the worker as
`attributes.groups`, from the same `Me` answer. It applies only to a prepared worker: a
deployment that serves UMF tables has none. Its tables never see the list, so there
`groupNames` decides nothing (it only adds the list to what `/session` shows).

| `groupNames` | The worker sees |
| --- | --- |
| absent | no `groups` attribute |
| `[{"group": "123456789012345", "name": "editors"}]` | the id of every group, and the `name` of each listed one. `[]` gives ids alone |
| `"workspace"` | the id and the display name of every group |

The list is sorted and has no duplicates. A `name` starts with a lowercase letter and has up to 64
of `a-z`, `0-9`, `_` and `-`, so it can never equal an id. Ids and names are each listed once.

The `workspace` form leaves out a display name that is empty, all digits, not printable or over
256 bytes, and still passes its id. With it, whoever can rename or create a workspace group can
change who a rule names. Prefer the list form.

- **Store the id.** Keep a group in a record as `GroupIdentity.id`, and compare it with
  `user.groups`; on Databricks that is the SCIM id, locally the group's one value. Use a mapped
  `name` only in the release's own rules.
- It needs `token` verification; the start is refused otherwise, and for a malformed `groupNames`.
- A person whose groups could not be read is refused. More than 1,000 groups is a failed read.
- A job's batch actor gets an empty list.
- The receipt identity has the list. So a retry with the same key after the person joined or
  left **any** group, or with `workspace` after a rename, is refused as `invocation_conflict`.
- On the local host a fixture actor that declares both `groups` and `attributes.groups` must
  declare the same groups, or the host refuses to start.

## Let a workspace group decide who may enter

Add `"admit": true` to an entry of `groupRoles`, and everybody in that group may use the
application, with the roles of their groups. Nobody has to be named, and `identityBindings` may be
empty:

```json
"groupRoles": [{"group": "123456789012345", "roles": ["member"], "admit": true}]
```

It needs `token` verification, a prepared worker or UMF tables, and a stores binding whose `components` list
`audit` and `identity` (run `stores-migrate`). `audit` keeps the record of each admission in the
database, because an App's own disk does not outlive a restart. The start is refused otherwise, for
`"admit"` with any value other than `true` (leave it out instead of writing `false`).

With UMF tables a group admits only the people you
have [added](hosting-lakebase-operate.md#add-a-person-to-installed-tables) with `tables-migrate --add-person`, and the host learns of them
when it starts again. Somebody in the group whom you have not added is refused, with `not_added` in the
record.

- **Choose the group with care.** Whoever can change its membership decides who gets in. Keep that
  with the operator and those the operator names, not with the application's administrator.
- **The roster says which workspace this is.** `Me` vouches for a person's user id and email, but
  not for the workspace part of the forwarded `<user id>@<workspace id>`. Where the roster has people,
  somebody a group admits must come with one of their workspace ids. With an empty roster, the host
  takes that part from the Apps proxy, as it does the email header.
- **The workspace must show the group.** The host reads only the person's own `Me`. A group that is not
  in that answer admits nobody.
- **Leaving the group ends access within 60 seconds** of the workspace reporting it. A call that is
  running then ends as `uncertain` if it changes data.
  - An agent's turn ends at its next gate, and a
  session stream at its next event or 15-second heartbeat, also when nothing happens in it. Both
  read the workspace again with the token they still hold, so a person who stays in the group keeps
  them. When the token has gone, after at most 900 seconds, they end too.
  - An open realtime channel ends at its next
  keepalive (15 seconds) after that, as `revoked`, and the audience `everyone` counts them.
- **The record has a row for each admission**, `identity:admitted`, about once a minute for somebody who
  is active, with the ids of the groups. A refusal is `identity:refused` with its reason.
- **A login belongs to the first person who used it.** The host pins it to their workspace user id.
  When the login passes to somebody else, or the same person comes back with a new user id, they are
  refused as `mismatch`.

  First remove what the old person was given: entitlement rows, then the
  application's own records. Then put the new user id on the roster, or release the pin as the
  provisioning identity:

  ```sh
  batten-databricks person-release BUNDLE DEPLOYMENT ana@example.com               # shows the pinned user id
  batten-databricks person-release BUNDLE DEPLOYMENT ana@example.com --user-id ID  # deletes the pin
  ```

  A running host may still admit the old person for up to 60 seconds. A login that was given access and
  never signed in has no pin. People on the roster are pinned at each start once `identity` is listed, so
  list it before you take somebody off the roster.
- **A notification to somebody a group admitted is refused**, because addresses come from the roster.
- **The App and its jobs need the same environment.** A job asking about somebody off the roster gets the
  error `not_known` ([jobs](jobs.md)).

This is tested with a fake workspace and local PostgreSQL 18, and not run on a workspace.

## Access records an application writes while it runs

A row rule can let a person read a record only when an access record names them (CONTRACT-035
rule 6). People must not write that record, so the application writes it as its own batch actor.
Declare the UMF table commands that may run that way, then call them from a hook:

```python
settings = {"batch_tables": {"writes": ["grant_access", "revoke_access"], "reads": ["list_grants"]}}

async def exclude_reader(call, context, proceed):
    # Check here that this caller may exclude this reader.
    batch = context.batch_tables()
    removed = await batch.write("revoke_access", {
        "document": {"string": call.inputs["document"]},
        "role": {"string": role_of(call.inputs["reader"])},
    }, key=call.key)
    return await proceed()   # record the exclusion as the caller
```

- **What it can do.** Only the listed commands. The model's batch policy still applies to each.
  - A listed write is refused to anyone who calls it as an operation or through `TablePort`, whatever
    they are granted. The hook decides who may cause the write.
- **A read can serve both.** A listed read stays available to people as an operation or through
  `TablePort`: each needs the usual grant and gets only the rows their own row rules allow. The same
  command through `context.batch_tables()` gets the batch actor's rows.
- **`write`** returns the number of rows changed, which may be 0. It raises `BatchTablesError`.
  `uncertain` means the change may have been made; the same key asks again safely.
  - Give each write of one command in a call its own key, for example one derived from `call.key`
    and the row. An empty key is `invalid`.
- **`read`** returns `rows` and a `cursor`. It sees what the batch role sees, which may be more than
  the caller sees, so compute with it and do not return it as it is.
- **Order.** Each batch write commits by itself. Remove access first and record a grant first, so a
  failure between the two leaves a person with less access, not more.
- **Audit and permission.** Each use, and each refusal, is recorded as
  `tables:batch:<command>` under the caller. With a
  permission ledger, each command is a request of its own, `tables/batch/<command>`.
- **Where.** `LocalRuntime` reads the setting from `capability_settings`. A host that builds
  `HostedTables` itself passes `batch=parse_batch_tables(settings["batch_tables"])` and binds
  `BatchTablesBindingConfig(tables.batch)`.
  - Hand an execution `tables.provider`, never `tables.batch`, which checks nothing about the caller.
  - Its login must be allowed to act as the batch
    role: an operator runs `batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE
    --grant-batch` once. The tables do not open without it.
  - The Databricks hosts bind it when the
    deployment serves UMF tables and its capability settings hold `batch_tables`.
