---
ddx:
  id: batten.databricks-remaining-work
  type: gap-analysis
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.gap-analysis-lakebase-databricks
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
    - id: SD-010
      kind: informed_by
---

# What is left before an agent application runs on Databricks

**Status**: Analysis and plan, 2026-12-15, against main `ec4f6b3`. Section 5 gives the state on
2026-12-16 and replaces the estimates in section 2. Nothing here is built by this
record. It follows the [gap analysis](gap-analysis-lakebase-databricks.md), whose slices 1 to 6
and 8 are merged (PRs #93 to #104). PR #105, merged on 2026-12-15, holds the fixes and results of
their workspace runs; where this record says "ran", it means in that PR.

**Goal.** One consumer, [Quoin](https://github.com/DocumentDrivenDX/quoin), deployed as a
Databricks App that embeds the batten host, with three agent workflows: questions about one
engagement's documents, company research, and a scheduled topic watch. All other work here is
ordered by that goal.

**Short answer.** The host, stores, agents, jobs and audit export each ran on the dev workspace.
Five things stopped the consumer; the first four are built and merged, and section 5 records them.

1. Resource entitlements (CONTRACT-035): built (#111, #143).
2. An agent session tied to the resource it is about: built (#110, #113, #116, #146).
3. An application writing its own access records while it runs: built (#114, #128, #145).
4. UMF tables on Lakebase: install with the platform's functions, roles and extensions named
   (UMF 0.10.21, #165), rehearsed on Lakebase; a recorded workspace run remains.
5. The consumer has its package, import checks and CI, and no workflow yet.

The fifth forms the longest chain that is left.

## 1. Remaining work

Owner is the repository that changes. "Path" says whether the goal waits for it.

### On the path

| # | Piece | Owner | State on 2026-12-15, updated by section 5 |
| --- | --- | --- | --- |
| R1 | **Resource entitlements.** Entitlement rows, `decide`, an operation's `resource` declaration, the check in `Host.invoke`, and the refusals `not_entitled`, `excluded`, `resource_required` and `entitlement_unavailable` | batten | Built and merged (#111, #143); see section 5 |
| R2 | **A session's scope.** `AgentRequest` carries the session id and the session's held scope, so the held-scope check and the `authorize` hook tell what a session is about | batten; Tether only if it has no server-side way to set `held` | Built and merged (#110, #113, #116, #146); see section 5 |
| R3 | **Access records written at run time.** An application lists batch commands and runs them as its own batch actor through the call's context, so a change to a team or an exclusion takes effect while the application runs, without a direct database connection | batten | Built and merged (#114, #128, #145); see section 5 |
| R16 | **Attributes on every agent frame.** The application's attributes hook describes tool calls, refused gates, dispatches and state frames as well as model-call frames | batten | Built and merged (#112, #147); see section 5 |
| R4 | **`toleratedFunctions`** (umf PR 207), then a UMF release | UMF | Arrived in UMF 0.10.20; 0.10.21 adds named roles and extensions and is pinned (#165); see section 5 |
| R5 | **UMF tables on Lakebase** (slice 7). Move the UMF pin, pass the named functions, serve `HostedTables` from the standalone and the embedded host, then prove UMF tables, `batten_store` and `batten_agent` in one Lakebase database | batten | Implementation built and merged (#119, #125, #149, #159, #151, #150, #162, #161, #165) and rehearsed on Lakebase; a recorded workspace run remains; see section 5 |
| R6 | **PR #105** (fixes from the workspace runs) | batten | Merged |
| R7 | **The consumer.** The first workflow on local PostgreSQL with an authored page (no React), the App with its `app.yaml`, then the other two workflows | Quoin | Its package, import checks and CI wiring are merged (Quoin PRs 4 and 5), on one pinned commit of batten main. No workflow is built |

### Needed for a complete deployment, not on the longest chain

| # | Piece | Owner | State |
| --- | --- | --- | --- |
| R8 | **Published packages.** No batten distribution is on PyPI; the only tag is `v0.1.0-alpha.1`, and the tree is `0.1.0a3`. `release.yml` publishes on a `v*` tag. A git pin serves the consumer's development and CI. The consumer's own release may not use one (its ADR-004), so that release waits for published wheels that contain R1, R2, R3, R5 and R16 | batten (owner decision 1) | Not released |
| R9 | **Tether's browser packages.** `@tether/client`, `@tether/react` and `@tether/ui` are not on the npm registry, and a git tag holds their sources as unbuilt workspaces, so it cannot be installed from. The prototype page is authored TypeScript and does not need them. The later web application does: Tether must publish them or attach built tarballs to its release | Tether | Not published |
| R10 | **A Tether release.** Main is 61 commits past 0.3.2 (automatic resume, recovery in passes, a SQLite store). Needed only if R2 changes Tether | Tether | Unreleased |
| R11 | **Admission by group.** Without it, a group grants roles but admits nobody; every person must be on the roster | batten (decision 2) | Built for a prepared worker (#193, 2026-12-17), with agents and realtime: a running turn and a followed stream end for a person no longer admitted, on the local host (#194) and on Databricks (#198), where a quiet session stream ends at its heartbeat. A realtime channel of such a person ends at its next keepalive (#205). Not run on a workspace. With UMF tables a group admits only people the operator added with `tables-migrate --add-person` (#204). Groups reach a prepared worker with `groupNames` (slice 1). A workspace run needs a test group assigned to the workspace. The dev login can make account groups but cannot assign one. Groups made in Entra did not reach Databricks within 67 minutes; one probably has to be added in Databricks first, which was not tried (SD-028 section 8.1) |
| R12 | **File transfer on the Databricks host.** Upload and download tokens are served by the local host and both Databricks hosts; on Databricks, a token one instance issues is honoured once by any instance sharing the application token store (`batten.postgres.transfers`); the local host keeps tokens in memory | batten | Merged (#117); tested across instances on local PostgreSQL 18, not run on a workspace |
| R13 | **Search over the organization's corpus.** batten has keyword search and exact pgvector ranking. It has no Databricks Vector Search provider and no approximate index | batten (decision 3) | Not built |
| R14 | **Replicas of one App.** Two Apps on one database stood in for two instances. Text is streamed only by the instance that runs the turn | batten | Not run |
| R15 | **One deploy path.** An operator runs `prepare_databricks_app.py`, `--provision`, `job-definitions` and writes `app.yaml` by hand. The consumer owns its own bundle; batten should keep the example and the guide exact | batten, Quoin | Example ran as an App in PR #105 |

### Known gaps the goal does not wait for

| Piece | Owner | State |
| --- | --- | --- |
| Two people with different grants at once (slice 5) | batten | Skipped by owner decision |
| A schedule that acts for a person | batten | Deferred (ADR-018) |
| A database login per person on Lakebase | batten | Open; recommended not now (decision 4) |
| Lakebase's PgBouncer endpoint with `SET LOCAL ROLE`; a connection total across instances | batten | Untested |
| `traceparent` on SQL, storage and messages | batten | Not built |
| Conditional writes on Volumes | Databricks (Files API 3.0 is off on the dev workspace) | Refused |
| Whether pgvector's own functions pass UMF's privilege check | batten, in R5 | Unproved |
| A graph served by a deployed host; `umf-weft` 0.4.59 to 0.4.62 and `umf-truss` 0.0.58 to 0.1.1 | batten | Not shown; pins lag |
| `umf-migration-runtime` is attached to the UMF GitHub release, not on PyPI | UMF | Works; an operator downloads it |
| MCP tool sources | Tether | Deferred |
| Stopping a host while a page is open. The local host now exits on Ctrl-C (#118), and the standalone Databricks host on SIGTERM (#122). A turn that is slow to stop can still meet the platform's kill after 15 seconds | batten | Merged; the fixes were not run on a workspace |
| The evaluation runner creates the session itself and its setup hook gets no session id; it has no checks for a refused tool, forbidden reply text or citations | batten | Not built; smallest step is to pass the session id to setup |
| The local host does not provision Tether's store or recover interrupted turns as the deployed host does | batten | Not built; a consumer calls the public store functions itself |
| The standalone Databricks host cannot start a session about named resources, because it runs no application code; the embedded host can | batten | Not built |
| A session whose held scope was revoked still shows its title in the person's list | batten | Not built |
| `pgserver-pg18` is pinned at 18.6.1 from a GitHub release; 18.7.0 is on PyPI and the consumer pins it | batten | Moved with R16 if the native suite passes |
| `receipts-prune` on a schedule; approver notifications; a requests table | batten | Not built |
| One audit row, and one write to wait for, for each event sent to a follower | batten | Kept by owner decision (#152) |

### By area

| Area | Ran on the workspace (PR #105) | Still missing |
| --- | --- | --- |
| Deploy | Standalone and embedded Apps; provisioning as one identity | R8, R15 |
| Identity | Token check, roster, group roles, a person's token for the whole response, scope report | R11 |
| Stores | `batten_store`, `batten_agent`, fresh credentials past one hour | A recorded workspace run of R5 |
| Agents | A streamed turn with a tool call as the person; follow past 301 seconds | R9, R13, R14 |
| Jobs | A job and a platform schedule as the service principal | None on the path |
| Observability | Audit rows that survive a restart; spans and audit frames in Unity Catalog tables | `traceparent` beyond model and egress calls |
| Embedded consumer | The example application | R5 (a recorded workspace run), R7 |

## 2. Dependency graph

An arrow means the target needs the source.

```mermaid
graph LR
  R1[R1 entitlements #111] --> R2B[R2 checks at agent gates #113]
  R2B --> R2C[follower reuse #116]
  R1 --> QA[Quoin: first workflow, local PostgreSQL]
  R2B --> QA
  R3[R3 access records at run time #114] --> QA
  R16[R16 attributes on agent frames #112] --> QA
  R5A[R5 UMF tables served #119] --> S1[SD-012 slice 1: own operations]
  R3 --> S1
  R1 --> S1
  R5B[R5 UMF 0.10.20 and named functions #125] --> DEP[Quoin: App on Databricks]
  R5A --> DEP
  S1 --> DEP
  S3[SD-012 slice 3: agent function queries] --> DEP
  QA --> DEP
  S1 --> S2[SD-012 slice 2: jobs on such a release]
  JL[job time limits #124] --> JE[embedded job entry #126]
  JE --> S2
  PER[ask about a person from a job, awaits the owner] --> TW[Quoin: scheduled topic watch on Databricks]
  S2 --> TW
  DEP --> CR[Quoin: company research on Databricks]
  DEP --> TW
  DEP --> GOAL[All three workflows deployed]
  CR --> GOAL
  TW --> GOAL
  R8[R8 batten release] --> REL[Quoin: first release]
  TA[Tether 0.4.0 with audit fix] --> REL
  DEP --> REL
  R9[R9 Tether browser packages] -.-> WEB[Quoin: web application, later stage]
  R11[R11 group admission] -.-> DEP
  R12[R12 file transfer #117] -.-> CR
  R13[R13 corpus search] -.-> CR
```

Numbers after `#` are batten pull requests; section 5 has their state. A dotted arrow is a need that has a workaround or belongs to a later stage: a roster for R11, no
uploads for R12, pgvector for R13, and the prototype's authored page for R9.

**weft is not on the path.** The batten runtime does not import it. It comes in through two
extras: `authoring` (the UMF toolchain) and `truss` (graph storage). The released wheels cover
Linux x86_64 and aarch64, and no weft change is asked for. The consumer's three workflows use no
graph.

**Publishing is not on the longest chain for development, and it is for a release.**
`novirhiza-tether` 0.3.2 is on PyPI. The batten wheels are not. The consumer develops, tests and
can deploy a development build on one pinned commit of batten main. Its ADR-004 forbids a git
dependency in a release, so its first release needs batten wheels on PyPI that contain R1, R2, R3,
R5 and R16. A batten release is one tag once those have merged; it adds no working days if it is
cut the day the last of them merges.

**UMF wheels.** `umf-core` 0.10.19 has Linux aarch64 wheels, so serverless jobs can install it.
umf#129, which reported them missing, can be closed.

### Critical path

R1 → R2 → R16 → Quoin's first workflow → Quoin as an App → company research → topic watch.

| Step | Estimate, working days | Ends on day |
| --- | --- | --- |
| R1, with R3 and the batten half of R2 beside it | 2 | 2 |
| R2 finished on R1 (one more day if Tether must change and release). R16 starts now and needs about two days; it takes only the session id from R2 | 1 | 3 |
| Quoin's first workflow on local PostgreSQL; its wiring is merged | 2 after R2 | 5 |
| Quoin as an App on Lakebase | 2 | 7 |
| Company research, then topic watch | 2 each | 11 |

R4 and R5 need about three days and start now. The App work starts on day 5, so they have two days
of slack. The UMF tag and its PyPI publishes wait for the owner's word, and each day of that wait
comes out of the two. The estimate
assumes the pace of PRs #93 to #104 (two days) and a review on the day a PR opens. The Quoin
steps are the least certain, because no workflow of it exists to measure.

## 3. Slices

One PR each, in the repository named, with CI tests on fabricated data.

| Slice | PR | Tests in CI |
| --- | --- | --- |
| R1 | batten | CONTRACT-035 conformance 1 to 5 and 8 to 10 on the approval desk |
| R2 | batten, and Tether if needed | Conformance 6 and 7: a session held to `A` refuses a record of `B` (`outside_scope`) for a person entitled to both; removing the allow row ends the session's access at the next gate, or within one second inside a running turn |
| R3 | batten | A declared operation changes an access record as the batch role; a person's call cannot; the change is visible to the next read, on local PostgreSQL |
| R4 | umf PR 207, then a release PR | Already in the PR |
| R5 | batten | Local PostgreSQL 18 with the three Lakebase functions recreated and a real UMF install beside both batten schemas |
| R16 | batten | A tool call, a refusal at a gate, a refusal at dispatch and a state change each carry the attributes; a hook that fails leaves the frame written without them |
| R11 | batten | A person in an admitting group and off the roster is admitted in `token` mode only; a failed group read refuses |

R12 to R15 start when a worker is free.

## 4. Decisions asked of the owner

No slice above waits for these.

1. **When does batten publish?** Recommended: tag one release when R1, R2, R3, R5 and R16 have
   merged, because the consumer's first release needs all five in published wheels. The consumer
   develops on a git pin until then.
2. **Should a group admit people?** *Decided on 2026-12-17: yes, as R11.* A deployment names the groups, the
   default stays nobody, and it needs `token` verification. Section 5 has the whole decision.
3. **Which search does the first deployment use?** Recommended: pgvector on Lakebase with exact
   ranking. A Databricks Vector Search provider waits until a corpus is too large for it.
4. **A database login per person on Lakebase?** Recommended: not now, as the gap analysis says.
5. **How do Tether's browser packages reach a consumer?** Recommended: Tether publishes them to
   npm from its release workflow. Until then it attaches built tarballs to its GitHub release. This
   is needed for the later web application, not the prototype.
6. **May a follower's read gates reuse an entitlement decision?** CONTRACT-035 forbids any reuse.
   With one follower and one held resource, one streamed text event costs about eight row reads
   and up to eight host calls, seven of them the follower's (measured with rows in memory).
   Recommended: amend the contract to allow at most one second of reuse for a follower's read
   gates only, never for the turn's own gates or for dispatch. Nothing is built for it.
7. **pgvector beside UMF tables.** pgvector brings 118 functions that PUBLIC may execute, and UMF
   then refuses to install in that database; `toleratedFunctions` cannot name them. R5 revokes
   them on every stores migration, which works when the provisioner owns them. Whether it does on
   Lakebase is unproved. Recommended: wait for the workspace check. If the platform owns them, the
   choice is two databases or a UMF allow-list by extension name.

## 5. State on 2026-12-16

Written against main `88154989`, the commit the consumer pins. It also records nine later
merges: #117, #120, #121, #144, #148, #160, #161, #169 and #171. "Merged after the pin" means on main
and not in the consumer's pinned commit. A rehearsal is a run
on the dev workspace from branches that were not merged; it is not a recorded result, and no
recorded workspace run of the consumer exists yet.

### What changed

- **Everything in batten on the path is merged.** Entitlements, session scope, access
  records at run time, attributes on agent frames, UMF tables served by both hosts, and the three
  slices of [SD-012](solution-designs/SD-012-application-operations-on-databricks.md) are on main.
- **Two rehearsals found what Lakebase itself does.** Its event triggers grant three of its own
  roles rights on every new table, and it owns pgvector's functions. UMF refused both. UMF 0.10.21
  (released 2026-12-16) accepts named grantees and named extensions; #165 moved the pin, and
  `stores-migrate --platform-extension` (#149, #159) accepts the extension for the stores.
- **The operator has public commands for the whole install and for every upgrade.** `tables-prepare`
  builds the files for an install (#151), for an upgrade and for a change of the tolerated lists
  (#161, merged after the pin). `tables-migrate` installs, upgrades and changes the lists (#162).
- **Tether 0.4.0 is released and pinned** (#154): queued audit records are no longer lost on close
  without a report, and an empty argument string in a streamed tool call is an empty object.
- **A follower's access is recorded once for each event sent** (#152), in place of one check for
  each event. The same session wrote 299 audit rows where it wrote 910.
- **A model with seed rows cannot be installed as UMF tables on Databricks.** The consumer deploys
  a model without seed sets and loads rows through its own operations.

### Pieces and pull requests

| Piece | Pull request | State |
| --- | --- | --- |
| R1 entitlements; the batch role only with entitlements | #111, #143 | Merged |
| R2 session scope, with a session started about named resources; checks at agent gates; follower reuse on the exact event route | #110, #113, #116, #146 | Merged |
| R3 access records at run time; reads for the batch actor; refusals on the batch path | #114, #128, #145 | Merged |
| R16 attributes on agent frames, a policy gate's refusal included | #112, #147 | Merged |
| R5 UMF tables served by both hosts; named platform functions | #119, #125 | Merged |
| R5 the platform's extension accepted for the stores | #149, #159 | Merged |
| R5 public commands: prepare the install, name a refused seed set, change the tolerated lists | #151, #150, #162 | Merged |
| R5 UMF 0.10.21: named grantees and extensions | umf PRs 235 to 237; #165 | Released and pinned |
| R5 files for an upgrade and for a change of the tolerated lists | #161 | Merged after the pin |
| A refused install leaves nothing behind | #148 | Merged after the pin |
| SD-012 slices 1 to 3; entitlement settings in the manifest | #130, #132, #133, #131 | Merged |
| Job time limits; a job started with the application's bindings | #124, #126 | Merged |
| An agent turn of the size the application declares | #142 | Merged |
| A follower's access recorded once for each event sent | #152 | Merged |
| A turn's own gates reuse an allowed answer about the session for one second | #169, #171 | Merged after the pin |
| Tether 0.4.0 | tether PRs 106 to 111; #154 | Released and pinned |
| Hosts stop on Ctrl-C and SIGTERM | #118, #122 | Merged |
| A job asks whether a person is still admitted; every refusal audited | #144, #160 | Merged after the pin |
| R12 file transfer on the Databricks hosts | #117 | Merged after the pin |
| Evaluation cases get their session | #120 | Merged after the pin |
| Local host creates and recovers agent sessions | #121 | Merged after the pin |
| A person who is no longer admitted loses a running turn and a stream followed in process (the first part of [SD-022](solution-designs/SD-022-a-persons-groups-on-the-databricks-host.md) slice 3) | #194 | Built for the local host, 2026-12-17 |
| The Databricks part of SD-022 slice 3: a turn and a session stream of a person admitted by a group ask again, and agents may be used with `admit` | #198 | Built, 2026-12-18. Not run on a workspace |
| The person's groups for a prepared worker: `groupNames`, `attributes.groups` and receipts ([SD-022](solution-designs/SD-022-a-persons-groups-on-the-databricks-host.md) slice 1) | #206 | Built, 2026-12-18. Not run on a workspace |
| SD-022 slice 4: a realtime channel of a person admitted by a group asks again, and realtime may be used with `admit` | #205 | Built, 2026-12-18. Not run on a workspace |
| R11 group admission, with the login pin and `not_known` for a job ([SD-022](solution-designs/SD-022-a-persons-groups-on-the-databricks-host.md) slice 2) | #193 | Built for a prepared worker, 2026-12-17. Not run on a workspace. With UMF tables it admits only people the operator added (next row) |
| The operator adds one person to installed UMF tables (`tables-migrate --add-person`), and with UMF tables a group admits only the people added (SD-033) | #204 | Built, 2026-12-18, on local PostgreSQL 18 with Lakebase imitated. Not run on a workspace. The host learns of an added person when it starts again |
| R13 corpus search; R14 replicas; R9 browser packages | none | Not started |
| Managing groups and their members from an application | [SD-032](solution-designs/SD-032-managing-groups-and-members.md) | Proposed for the local host, 2026-12-17. Not built. In Entra ID: parked, and not on the path |

### Critical path

The consumer pins main `88154989`, the merge of #165 → a recorded run of the first workflow on the dev
workspace → company research and topic watch on Databricks. Scheduled topic watch also needs #144
and #160, which the pin does not include.

The recorded run needs, in the consumer: a model without seed sets and an operation that loads its
rows, a session started about its engagement, and the roles of its operations. It needs two people
who sign in themselves: the owner, and the second person, named by the owner. It also proves on a
workspace what only rehearsals and local tests have shown: the install in both orders with
Batten's own commands, a tool call with empty arguments on a served Claude endpoint, a session
held to its resource, and an approval by a second person.

### Before a consumer goes live on Lakebase

Limits a consumer's readiness check must record. Each is stated in the guide by the pull request
named.

| Limit | From |
| --- | --- |
| The platform's superuser role holds every right, with grant option, on the application's tables. It can change audit rows and empty a table. Its gateway and reader roles can read them | #165 |
| Every role of the database can execute the functions of a platform-owned extension that the operator names, also those an update adds | #149, #165 |
| UMF does not check what a named function does, and does not report a right the platform later adds for a named role | #125, #165 |
| A grant to a role that is not named lets a running host continue and stops every host start, until the lists are changed | #165 |
| After a change of the tolerated lists a running host answers `unavailable` until it is restarted. A host serves only the installed model its release names, so a table upgrade is an outage from the upgrade until the hosts run the new release | #162, #119 |
| The function and extension checks run at install and upgrade, not at start or per call | #125 |
| A follower's access is recorded once for each event sent, and each event waits for that one audit write | #152 |
| Inside a running turn, and during one read of its result, the removal of a person's access takes effect within one second, not at the next gate | #169, #171 |
| On Volumes, an upload does not replace an object only because the host assigns the key. A writer outside the host is not bound | #117 |
| Frames described in the background are lost if the host dies first | #112 |
| A model with seed rows, or an index step that forbids a transaction, is refused at install | UMF |
| A prepared release that starts to declare entitlements can use the database of the old one only when the entitlement record and its policy were already installed (`batten-databricks readmit`, SD-024) | #143 |
| A stop that takes longer than the platform's 15 seconds is killed; a turn that ignores cancellation can use 10 of them | #122 |
| A job asking about a person knows the pinned roster only: not workspace groups, and not a person the workspace deactivated. Where a group admits people it gets `not_known` for everybody else | #144, R11 |
| Lakebase is reached only from inside the workspace, so the operator's database steps run as a job there. Their certificate check needs no setting: it uses the `certifi` bundle batten ships | #165, #318 |
| The lintel extra cannot be installed from an index, because UMF's generated executor is not published | UMF |

### Decisions

Answered since section 4 was written: a follower's read gates may reuse an allowed decision for
one second (#116), and so may a turn's own gates (#169) and those of one read of its
result (#171); one required audit row for each event sent to a follower (#152); UMF 0.10.20
and 0.10.21 and Tether 0.4.0 could be published; a job may ask whether a person is still admitted
(#144); the first deployment uses the dev workspace, two identities and batten wheels built from
one pinned commit. Still open: 1 and 3 to 5 of section 4.

Answered on 2026-12-17, from [SD-030](solution-designs/SD-030-permission-gate-cost.md):
- One recorded check may stand for one read-back of a session, with the number of messages and their
  range. CONTRACT-033 and CONTRACT-035 say what it means and when it is allowed.
- Tether is asked for three changes: renew the lease in the append's commit
  ([tether #113](https://github.com/DocumentDrivenDX/tether/issues/113)), check the schema once per
  connection ([tether #114](https://github.com/DocumentDrivenDX/tether/issues/114)), and ask one gate for
  one read-back ([tether #115](https://github.com/DocumentDrivenDX/tether/issues/115)).

All three are in Tether 0.4.1; batten now pins 0.4.2. For #114 Tether chose one statement in each
transaction in place of three, not one check per connection. Each read-back now has one audit row, with
the number of messages and their positions. The effect on a workspace is not measured yet.

Fixed in Tether 0.4.2: followers that replay a session's history lost agent audit records (#199).
Tether queues a record of every gate for batten's sink, at most 256 waiting, and drops what else it is
given while the queue is full. Each replayed event asked `read_session` up to four times, and batten
threw away a follower's allowed gates only after they had taken a slot, so three followers each
replaying the 570 events of a session (200 renames) dropped about 3,950 records (`dropped_full`), and
any turn running at the same time could have lost its own records. Tether 0.4.2 asks once for each event a follower replays on a session stream,
and twice on an owner-wide stream: the follow loop's two checks were the same question, and the web
API no longer takes a session snapshot before every frame. With 0.4.2 the #199 test drops nothing and is
an ordinary test (`tests/local/test_follower_replay_audit.py`). Tether 0.4.2 also lets a sink decline a
record before it is queued (`accepts_audit`, counted as `declined`). Batten's sink uses it to decline
exactly the records it would throw away: a follower's allowed gates, whose row batten writes itself, and
the kinds it has never written. A replay then takes no queue slot; the #199 test checks that.

Decided on 2026-12-17, for managing groups and their members
([SD-032](solution-designs/SD-032-managing-groups-and-members.md)):

- It is done with UMF actions on the real identity store, never on a copy.
- The design is for the local host, whose store is a table in its database.
- A person is not asked to sign in to Entra. Changing groups in Entra ID is therefore parked. A limited
  permission for the application's own registration may be an alternative. It is not verified for a
  Databricks App.
- UMF is to be asked for actions that declare an effect outside their database, when the Entra part is taken
  up and not before.
- The group that admits people to an application is excluded. Only the operator adds people.

Decided on 2026-12-17, for who may use an application
([SD-022](solution-designs/SD-022-a-persons-groups-on-the-databricks-host.md)):

- Being in a group in the identity store admits a person. Configuration binds the application's roles to
  groups, and says which groups admit. Nobody is added by name, except with UMF tables (2026-12-18,
  below). This is decision 2 of section 4.
- Nobody admits people from inside an application.
- An application with UMF tables stays refused for admission by group, until UMF supports one shared
  database role with a signed person. A UMF design of that has started. Spare roles
  ([SD-031](solution-designs/SD-031-people-added-after-a-table-install.md)) are rejected and on hold.

Decided on 2026-12-18, replacing the last point above:

- For now the operator adds a person to an application with UMF tables with one small command, which
  creates that person's database role. It is built (#204).
- With UMF tables a group admits a person only if the operator has already added them. Nobody is created
  from group membership.
- The first deployment has two people, fixed when its tables are installed.
- One shared database role with a signed person is paused by the owner. UMF's first slice of it is merged
  and stays; nothing more is built there.
- Without UMF tables nothing changes: with a prepared worker a group admits people without naming them
  (#193).

Decided on 2026-12-21, replacing the pause above:

- One shared database role with a signed person is resumed, and the owner accepts that the database then
  trusts the person the host signs instead of separating people by role. An installation chooses it at
  install; per-person installations and the operator's command stay. The design is
  [SD-035](solution-designs/SD-035-a-person-added-while-the-host-runs.md); nothing is built.
