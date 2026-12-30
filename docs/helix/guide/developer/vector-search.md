# Vector search

Providers: [`batten.vector.sqlite`](provider-vector-sqlite.md), [`batten.postgres.vector`](provider-postgres-vector.md). This page is the guide to using the capability; each provider page is the reference for its constructor, settings and limits.

`batten.vector` implements `batten.search.vector/1`
([CONTRACT-026](../../02-design/contracts/CONTRACT-026-vector-search.md)): an index per
declared collection with upsert, delete, top-k queries and keyword search. Batten stores and ranks vectors;
it does not produce them. Use `batten.model` or your own embedder for that.

## Declare

```python
settings = {"vector_search": {"collections": [
    {"id": "docs", "dimensions": 768, "metric": "cosine", "filter_fields": ["kind", "year"],
     "text": True},
]}}
```

`metric` is `cosine` (default), `dot` or `l2`. Every score is higher-is-better: cosine
similarity, dot product, or minus the L2 distance. `text` (default false) turns on keyword
search for the collection.

## Use

```python
from batten.vector import Item, collection

docs = collection(context, "docs")
await docs.upsert([
    Item("memo-7", embedding, readers=["sam", "kim"], fields={"kind": "memo", "year": 2025},
         text="The lease runs to June."),
    Item("faq-1", other, readers=["*"]),                 # "*" is everyone
])
matches = await docs.query(query_embedding, k=5, filter={"kind": "memo"})
matches[0].id, matches[0].score, matches[0].fields
found = await docs.search("lease june", k=5)                # items holding both words
await docs.delete(["memo-7"])
```

- **Access.** Every item names the identities that may see its source record. A query only
  returns items whose `readers` include the caller or `*`; replacing or deleting an item the
  caller cannot read is `permission_denied`.
- **Vectors** must have exactly `dimensions` finite numbers (`invalid_value`). `fields` may
  hold only declared `filter_fields`, as strings, numbers, booleans or null; `filter` is
  equality on those fields.
- **Keyword search.** `search` returns items whose `text` holds every word you give, under the
  same reader rule and filters. Words are runs of letters and digits, case folded: no
  stemming, stop words, phrases or prefixes, and text in scripts without spaces is not
  segmented. Give the words that matter, not a whole question. The text is not returned; keep
  it in the source record. Scores only order one result: never compare them with `query`
  scores or with another provider's. Items indexed without `text` are not found until you
  upsert them again.
- **Caps.** `k` above the host's `max_k` and batches above `max_batch` are `limit_exceeded`.
- Calls are audited as `vector:query|search|upsert|delete:<collection>` with the outcome, never
  vectors, text, fields or reader lists.

## Extract passages

```python
from batten.vector import PlainText, extract_passages

passages = await extract_passages(PlainText(), data, "text/markdown")
passages[0].text, passages[0].locator          # Locator(kind="offset", start=0, end=1840)
```

`PlainText` reads UTF-8 text and Markdown and packs paragraphs into passages. For a PDF or an
office format, write an object with `media_types` and `async extract(data, media_type, limits)`
that returns `Passage` values, with `page` locators if it has pages. `extract_passages` checks
its answer against `ExtractLimits` and refuses a document over a limit (`limit_exceeded`), a
type it does not read (`unsupported_media_type`) and bytes it cannot read (`unreadable`).
Batten does not embed or index the passages for you.

## Bind (host)

```python
from batten.capabilities import HostCapabilities, VectorBindingConfig
from batten.vector import Limits
from batten.vector.sqlite import SqliteVectorStore

HostCapabilities(gate, capture, settings,
                 vector=VectorBindingConfig(SqliteVectorStore(path), Limits(max_k=100)))
```

`LocalApplication.vectors` carries the binding in the local host. Any object that satisfies
`batten.vector.Backend` can be bound; keyword search also needs `KeywordBackend`.

### PostgreSQL (pgvector)

`batten.postgres.vector.PostgresVectorStore(source, scope)` stores items in the `vector_items`
table of the PostgreSQL store family (`batten.postgres`). On the Databricks host, list `vector`
in the `batten.postgres.stores` binding's `components` and declare `vector_search`; the host
builds the store (`DatabricksBindings.vector_limits` sets `Limits`). The extension is created
by the provisioning identity (`stores-migrate`), never at runtime; the store finds its schema
from `pg_extension` and qualifies every type and operator, because store transactions run with
`search_path = pg_catalog`.

Each `stores-migrate` run takes EXECUTE on the extension's functions away from PUBLIC and gives it
to the stores' runtime role, because UMF refuses to install tables in a database where every role
can execute them. Grant it yourself to any other role that uses the extension there. Run
`stores-migrate` again after you update the extension, which can add functions. Only their owner
can do this. If the provisioning login is not the owner, a deployment with UMF tables is refused and
any other one gets a warning.

On Lakebase the platform owns them, also when your login created the extension (measured on a
workspace, pgvector 0.8.7). You can accept that for one extension by name:

```
batten-databricks stores-migrate BUNDLE DEPLOYMENT --login ROLE --platform-extension vector
```

- **What you accept.** Every role of the database can execute the extension's functions. Batten does
  not take that right away. pgvector's compute on values the caller already has. If your login owns
  some of the extension's functions, the run closes those as usual and leaves only the others open.
- **What is still refused.** Any other function that every role can execute, except a `plpgsql` event
  trigger function, which nobody can call. Also an extension that is missing, that no listed
  component needs, or whose open functions your login all owns.
- **Name it on every run.** A run without the option is refused as before. The choice is kept in
  `<schema>.store_platform_extensions`. The host reads it at start, logs it as a warning and starts.
- **After an extension update.** Functions the update adds are part of the extension, so they are
  open and accepted too. The host does not check them at start.
- **Who can widen it.** The owner of an extension can add a function they own to it with `ALTER
  EXTENSION ... ADD FUNCTION`. On Lakebase the provisioning login owns the extension, so it can widen
  what every role may execute. The next run closes such a function only if the login still owns it.
- **UMF tables in the same database.** UMF accepts these functions when its configuration names the
  extension too, in `"toleratedExtensions": ["vector"]`. Run `stores-migrate` with the option before the
  tables are installed, or after it and then [change the
  list](hosting-lakebase-own.md#change-the-tolerated-lists-later) ([both orders](hosting-lakebase-shared-role.md#two-orders-on-lakebase)).

This is tested on local PostgreSQL 18 with another role as the owner. In a rehearsal on Lakebase the option
passed before and after the tables install, without a vector query. A recorded workspace run remains.

Keyword search needs migration 2 of the `vector` component. Run `stores-migrate` before starting
hosts with this version: they refuse an older schema. An older host still runs against the new
schema, but an item it replaces keeps its old words until a newer host upserts it.

A query ranks only items the caller may read, inside one statement, so asking for `k` returns
`k` readable items when that many exist. Not guaranteed: `readers` is a snapshot taken at
upsert, so revoking access to a source record does not change indexed items until the caller
upserts again; a person who can read an item can replace or delete it; and
`permission_denied` on upsert or delete tells the caller the id exists. To change a
collection's dimensions use a new collection id: rows with the old dimension are skipped, and
stay until deleted. A persistent `unavailable` on `query` can mean the collection is too
large to scan within `scan_timeout_ms` (default 5 s).

## Limits

- Both stores rank exactly by scanning the collection on every query: SQLite suits local use
  and small corpora and is single-machine; pgvector suits tens of thousands of items per
  collection (unmeasured) and has no approximate index.
- Filters are type-aware: `True` does not match `1`; null matches a missing field. Values with
  NUL or lone surrogates, non-finite numbers and components beyond float32 are refused.
- `readers` is supplied by the caller; it is not derived from a source record's grants.
- Keyword search has no hybrid ranking with vectors; run both and combine the ids yourself.
