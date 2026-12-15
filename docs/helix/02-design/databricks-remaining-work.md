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

**Status**: Analysis and plan, 2026-12-15, against main `ec4f6b3`. Nothing here is built by this
record. It follows the [gap analysis](gap-analysis-lakebase-databricks.md), whose slices 1 to 6
and 8 are merged (PRs #93 to #104). PR #105, merged on 2026-12-15, holds the fixes and results of
their workspace runs; where this record says "ran", it means in that PR.

**Goal.** One consumer, [Quoin](https://github.com/DocumentDrivenDX/quoin), deployed as a
Databricks App that embeds the batten host, with three agent workflows: questions about one
engagement's documents, company research, and a scheduled topic watch. All other work here is
ordered by that goal.

**Short answer.** The host, stores, agents, jobs and audit export each ran on the dev workspace.
Five things still stop the consumer:

1. Resource entitlements (CONTRACT-035) are a record, not code.
2. An agent session cannot be tied to the resource it is about.
3. An application cannot write its own access records while it runs.
4. UMF tables do not install on Lakebase.
5. The consumer has its package, import checks and CI, and no workflow yet.

The first three and the fifth form the longest chain. The fourth is shorter and runs beside it.

## 1. Remaining work

Owner is the repository that changes. "Path" says whether the goal waits for it.

### On the path

| # | Piece | Owner | State on 2026-12-15 |
| --- | --- | --- | --- |
| R1 | **Resource entitlements.** Entitlement rows, `decide`, an operation's `resource` declaration, the check in `Host.invoke`, and the refusals `not_entitled`, `excluded`, `resource_required` and `entitlement_unavailable` | batten | Not built. Only rule 7 (deny by default) and the row-rule backstop of CONTRACT-035 exist. No package contains `decide` or any of the refusal codes |
| R2 | **A session's scope.** `AgentRequest` carries no session id, `batten.tether` has no call that sets a session's held scope, and Tether refuses `held` in settings from every client (`managed_setting`). So the held-scope check and the `authorize` hook cannot tell what a session is about. Today a person entitled to two resources can read the second in a session about the first | batten; Tether only if it has no server-side way to set `held` | Not built |
| R3 | **Access records written at run time.** `LocalTables` and `HostedTables` open with an empty batch registry, so only a direct database connection can write as the batch role. A change to a team or an exclusion must take effect while the application runs | batten | Not built |
| R16 | **Attributes on every agent frame.** The application's attributes hook describes model-call frames only. A refused tool call is recorded with its session but not with what the application says it belongs to, such as its resource and workflow version. Tool, refusal and state frames need the same hook | batten | Not built; CONTRACT-001 lists it as not built |
| R4 | **`toleratedFunctions`** (umf PR 207), then a UMF release | UMF | Open, CI green on 2026-12-12, no review, conflicts with main in `CHANGELOG.md` and two generated files |
| R5 | **UMF tables on Lakebase** (slice 7). Move the UMF pin, pass the named functions, serve `HostedTables` from the standalone and the embedded host, then prove UMF tables, `batten_store` and `batten_agent` in one Lakebase database | batten | Waits for R4. The binding parses, but no host serves `HostedTables` |
| R6 | **PR #105** (fixes from the workspace runs) | batten | Merged |
| R7 | **The consumer.** The first workflow on local PostgreSQL with an authored page (no React), the App with its `app.yaml`, then the other two workflows | Quoin | Its package, import checks and CI wiring are merged (Quoin PRs 4 and 5), on one pinned commit of batten main. No workflow is built. Document search is the last part it can build before R1 and R2 |

### Needed for a complete deployment, not on the longest chain

| # | Piece | Owner | State |
| --- | --- | --- | --- |
| R8 | **Published packages.** No batten distribution is on PyPI; the only tag is `v0.1.0-alpha.1`, and the tree is `0.1.0a3`. `release.yml` publishes on a `v*` tag. A git pin serves the consumer's development and CI. The consumer's own release may not use one (its ADR-004), so that release waits for published wheels that contain R1, R2, R3, R5 and R16 | batten (owner decision 1) | Not released |
| R9 | **Tether's browser packages.** `@tether/client`, `@tether/react` and `@tether/ui` are not on the npm registry, and a git tag holds their sources as unbuilt workspaces, so it cannot be installed from. The prototype page is authored TypeScript and does not need them. The later web application does: Tether must publish them or attach built tarballs to its release | Tether | Not published |
| R10 | **A Tether release.** Main is 61 commits past 0.3.2 (automatic resume, recovery in passes, a SQLite store). Needed only if R2 changes Tether | Tether | Unreleased |
| R11 | **Admission by group.** A group grants roles but admits nobody; every person must be on the roster | batten (decision 2) | Not built. A workspace run needs a group the login cannot create |
| R12 | **File transfer on the Databricks host.** Upload and download tokens work on the local host only, and are not shared between instances. Uploads and saved artifacts need them | batten | Not built |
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
| `umf-access[generated]` pins `umf-access-generated-executor`, which is not on PyPI, so batten's `lintel` extra cannot be installed from an index | UMF | Not published |
| MCP tool sources | Tether | Deferred |
| The local host never exits on Ctrl-C while a page is open | batten | In work |
| The evaluation runner creates the session itself and its setup hook gets no session id; it has no checks for a refused tool, forbidden reply text or citations | batten | Not built; smallest step is to pass the session id to setup |
| The local host does not provision Tether's store or recover interrupted turns as the deployed host does | batten | Not built; a consumer calls the public store functions itself |
| The standalone Databricks host cannot start a session about named resources, because it runs no application code; the embedded host can | batten | Not built |
| A session whose held scope was revoked still shows its title in the person's list | batten | Not built |
| `pgserver-pg18` is pinned at 18.6.1 from a GitHub release; 18.7.0 is on PyPI and the consumer pins it | batten | Moved with R16 if the native suite passes |
| `receipts-prune` on a schedule; approver notifications; a requests table | batten | Not built |
| One recorded access check for each event delivered to a follower | Tether | Kept by owner decision |

### By area

| Area | Ran on the workspace (PR #105) | Still missing |
| --- | --- | --- |
| Deploy | Standalone and embedded Apps; provisioning as one identity | R8, R15 |
| Identity | Token check, roster, group roles, a person's token for the whole response, scope report | R1, R2, R11 |
| Stores | `batten_store`, `batten_agent`, fresh credentials past one hour | R3, R4, R5 |
| Agents | A streamed turn with a tool call as the person; follow past 301 seconds | R2, R9, R13, R14 |
| Jobs | A job and a platform schedule as the service principal | None on the path |
| Observability | Audit rows that survive a restart; spans and audit frames in Unity Catalog tables | R16; `traceparent` beyond model and egress calls |
| Embedded consumer | The example application | R1, R2, R3, R5, R7, R12 |

## 2. Dependency graph

An arrow means the target needs the source.

```mermaid
graph LR
  R1[R1 entitlements] --> R2[R2 session scope]
  R1 --> QA[Quoin: first workflow, local PostgreSQL]
  R2 --> QA
  R3[R3 access records at run time] --> QA
  R2 --> R16[R16 attributes on agent frames]
  R16 --> QA
  GIT[batten pinned by git commit, wiring merged] --> QA
  R4[R4 umf PR 207 and release] --> R5[R5 UMF tables on Lakebase]
  R5 --> DEP[Quoin: App on Databricks]
  QA --> DEP
  R9[R9 Tether browser packages] -.-> WEB[Quoin: web application, later stage]
  R8[R8 batten release with R1 R2 R3 R5 R16] --> REL[Quoin: first release]
  DEP --> REL
  DEP --> CR[Quoin: company research]
  CR --> TW[Quoin: topic watch]
  DEP --> GOAL[All three workflows deployed]
  TW --> GOAL
  R11[R11 group admission] -.-> DEP
  R12[R12 file transfer] -.-> CR
  R13[R13 corpus search] -.-> CR
```

A dotted arrow is a need that has a workaround or belongs to a later stage: a roster for R11, no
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
| R2 | batten, and Tether if needed | Conformance 6 and 7: a session held to `A` refuses a record of `B` (`outside_scope`) for a person entitled to both; removing the allow row ends the session's access at the next gate |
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
2. **Should a group admit people?** Recommended: yes, as R11. A deployment names the groups, the
   default stays nobody, and it needs `token` verification.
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
