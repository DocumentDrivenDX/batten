# Studio records as UMF tables with Python operations

A studio-shaped application with no worker and no Node: four UMF tables (team, team member, app,
app version) with UMF row rules, three of the studio's operations written in Python over the table
port, and two small operator hooks. Each table command runs as the person who called, in their own
database role, under the row rules. All people and data are fabricated.

| Piece | File |
| --- | --- |
| The model and its row rules, built in Python | [model.py](studio_records/model.py) |
| `create_team`, `register_app`, `save_version`, `versions`, `studio_page` | [operations.py](studio_records/operations.py) |
| The operator's hooks | [hooks.py](studio_records/hooks.py) |
| The local host | [local.py](studio_records/local.py) |
| The Databricks App (embedded host) | [app.py](app.py) |

## What the rules say

- A team is seen by the person who made it and by its members: a member row naming the person, or
  naming a group role the person holds (UMF's `memberOf`; no run here writes such a row). A person may make a team only as its maker.
- People may not write member rows. `create_team` writes the team as the caller; its hook then
  writes the caller's admin membership as the application's batch actor
  ([CONTRACT-035](../../docs/helix/02-design/contracts/CONTRACT-035-resource-entitlements.md)
  rule 6). UMF refuses rules that depend on each other in a cycle, so member rows cannot also be
  guarded by the team they belong to.
- An app is seen by its owner and by the members of its team. A person registers an app only as its
  owner, in a team they can see.
- A version is seen with its app and saved only by a person who can see the app, as themselves.
  Its hook checks that the saved text is a valid UMF document (`umf.validate_document`) and stores
  it with its SHA-256. The studio's own vocabularies (`umf.app`, `umf.ux`) are not checked: the
  validator keeps them as unknown extensions.
- Repeating a change with the same key returns the first result.

## Run it locally

With PostgreSQL 18 through pgserver, from the repository root:

```sh
uv sync --frozen --all-packages
PYTHONPATH=packages/batten/src:packages/batten-local/src:packages/batten-storage/src:examples/studio-records \
  uv run python -m studio_records.local --data .local/studio-records
```

The first run installs the tables; later runs reuse them. It prints one line per call: a team and
an app made by one builder, two versions, an invalid document refused by the hook, another
builder's writes refused by the row rules, and what each of them sees. The host's audit is in
`.local/studio-records/audit.jsonl`.

`tests/hosted/test_studio_records.py` runs the same operations on the embedded Databricks host
against PostgreSQL 18 imitating Lakebase (`uv run pytest -m integration tests/hosted/test_studio_records.py`).

## On Databricks

[app.py](app.py) embeds the host. The deployment follows the hosting guide's
[own operations](../../docs/helix/guide/developer/hosting.md#run-an-applications-own-operations):
prepare with `--embedded --operations studio_records.operations:DECLARED`, a capabilities file that
names the hooks, `batch_tables: {"writes": ["insert_member"]}` and the `audit` and `permissions`
stores, and the DSN binding. Install the tables as the operator, run `--grant-batch`, and approve the
`tables/batch/insert_member` request before the App serves.

## What it does not do

The page is not built: `studio_page` returns what the studio's page would read, assembled from table
reads as the person. A team's members are seen only by themselves, not by each other. Roles within a
team (admin, builder, member) are stored but not used by the rules, which cannot compare a field
with a fixed value. `create_team` is two commits, the team and then the membership, not one
transaction.
