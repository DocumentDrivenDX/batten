---
ddx:
  id: SD-026
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-029
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: SD-006
      kind: informed_by
    - id: SD-007
      kind: informed_by
---

# SD-026: Reading a service's answer page by page, and calling once per value

**Status**: Proposed. Nothing in it is built. It extends network egress
(`batten.network.egress/1`, CONTRACT-029) additively, so it adds no capability to the service
inventory. The `network-egress` entry lists it as a gap.

## 1. Why

Network egress makes one request per call. `Connection.request` sends one request to the
connection's host and returns one bounded reply. That covers a single read or write. Importing
from another service usually takes more:

- **Pages.** Most list APIs answer a page at a time. GitHub's REST API puts the next page in a
  `Link` header. GraphQL APIs return a cursor that goes back into the request body. Others take a
  page number or an item offset.
- **One call per value.** A person picks some repositories, and the import lists the pull requests
  of each. The same operation runs once for each value, and each imported row says which value it
  came from.
- **Values from the person's rows.** The values for each call come from rows the person may see,
  such as the repositories they chose, and from nothing they may not.

A hook can loop over `request` today, but it can't follow a `Link` header: the application gives
a path, never a host or a whole address. Each hook would also redo the stopping rules and the
bounds. Hosts that admit no hook code can't do it at all.

The first consumer is UX Builder Studio. An app it builds declares connections in `umf.connect`.
An operation there may say `paging` (link, cursor, page or offset) and `each` (a list of values),
and its request values may read the person's rows. The studio's own connector code does this
today. It shows what the host must do:

- follow the next page by one of four rules, only to the connection's host;
- stop at the last page, after `maxPages` (default 5, at most 20), or at 256 items, the bound of
  one `umf.actions` write frame;
- when it stops early, bring in what fits and say there is more, rather than fail;
- call an operation at most 25 times in one run, once per value, and give that value to the
  request and to the import's mapping.

## 2. What does not change

- Every CONTRACT-029 rule applies to every request a run sends, including followed links:
  `https` only, the exact approved host, port 443, the public-address rule, no redirects, declared
  methods only, one deadline and one size cap per request, and no `Authorization` or `Cookie` from
  the application.
- Each request asks the permission ledger again, as `request` does. Revoking a host or a pairing
  stops the next page.
- `Connection.request` is unchanged. This adds a second method beside it.
- A run's result goes to the hook. It writes nothing. Rows are written by the operation, through
  its write frame, as today.

## 3. Design

### 3.1 A paged run: `Connection.collect`

```python
run = await context.egress().connection("github").collect(
    "GET",
    [Request("/repos/acme/web/pulls", query={"state": "open", "per_page": "100"}, value="acme/web"),
     Request("/repos/acme/api/pulls", query={"state": "open", "per_page": "100"}, value="acme/api")],
    items_at="",                       # a JSON pointer to the list in each answer
    paging={"kind": "link"},
    max_pages=5,
)
run.items      # ({"item": {...}, "value": "acme/web"}, ...), at most 256
run.more       # True when it stopped before the end
run.pages      # requests sent
```

- **Requests.** One to 25. The hook builds each from one value (§3.3). `value` is any JSON value,
  returned with every item that request's pages gave. It is never sent.
- **Items.** `items_at` is a JSON pointer to the list in each answer. The default is the whole
  answer. An object there is one item, and nothing there is no items.
- **Order.** Requests run one after another, in the order given, and pages in order. Nothing runs
  in parallel, so a run is as gentle on the service as a loop would be.
- **Method.** Any declared method. A GraphQL query is a `POST`.

### 3.2 Paging rules

`paging` is optional. Without it each request sends once.

| `kind` | Next request | Last page when |
| --- | --- | --- |
| `link` | the `Link` header's `rel="next"` address | there is no `rel="next"` |
| `cursor` | the value at `next` in the answer, sent as `param` | the value is missing, `null` or `""`, or `more` points at a false value |
| `page` | `param` set to `start + n` (`start` default 1) | the page had no items, or fewer than `size` |
| `offset` | `param` set to `start + n × size` (`start` default 0) | the page had no items, or fewer than `size` |

- **Where `param` goes.** `in: "query"` (the default) sets a query parameter, replacing any of the
  same name. `in: "body"` takes `param` as a JSON pointer into the JSON body, such as
  `/variables/after` for a GraphQL cursor. The host creates the objects along the pointer. A
  pointer may not reach outside the body's own objects.
- **Following a link.** The host parses the address and checks it before anything is sent: `https`,
  the connection's exact host, port 443, no user or password. Anything else ends the run as
  `egress_refused`. The address's own path and query are used. The hook's query is not added again.
  Link paging is for `GET` only, since the address stands for the whole next request.
- **`more`** is an optional pointer to a has-next value, such as
  `/data/repository/pullRequests/pageInfo/hasNextPage`. It is read before `next`.
- **`size`** is required for `offset` and optional for `page`. Without it, `page` stops at the
  first empty page.
- `paging` is checked when the run starts. A bad one (an unknown kind, `cursor` without `next`, a
  `link` with `in`, a body pointer that is not a pointer) is `invalid` and nothing is sent.

### 3.3 Calling once per value

The hook works out the values and builds one request per value: a path with the value in it, a
query, or a body. The host doesn't evaluate expressions. `umf.app.expr` stays with the
application and its worker. What the host adds:

- **A bound.** At most 25 requests in one run. More is `invalid`, and nothing is sent. The
  studio's message ("would be called 30 times; one run calls it at most 25 times, so choose
  fewer") is the application's to show.
- **The value on every item**, so the operation's mapping can write it (for example, the
  repository a pull request came from).
- **One run.** The page and item bounds count across all the requests, not per request.

### 3.4 Values from the person's rows

A run's values often come from the rows the person may see, such as the repositories they chose.
They must be read as that person, with the same authorization and row policies as any page's read,
and never with a privileged read.

The hook context gains `reads()`. It runs a read operation the release declares, as the call's
actor, through the host's existing selected execution (CONTRACT-001, `invoke_selected`). The
operation's roles, entitlements, row policies and field visibility all apply, and it is audited as
that read. It returns at most 256 rows, and it never writes.

```python
chosen = await context.reads().invoke("my-repositories", {}, first=25)
requests = [Request(f"/repos/{r['full_name']}/pulls", value=r["full_name"]) for r in chosen.rows]
```

A batch actor (a scheduled job) reads as the batch role, under the rules that role already has.

### 3.5 Bounds and stopping

| Bound | Default | Ceiling | Set by |
| --- | --- | --- | --- |
| Requests in a run (`each`) | 25 | 25 | the host; the operator may lower it (`Caps.collect_values`) |
| Pages per request | 5 | 20 | the call's `max_pages`; the operator may lower the ceiling (`Caps.collect_pages`) |
| Items in a run | 256 | 256 | the call's `max_items`; fixed by the write frame's bound (SD-006) |
| Per request | as `request` | as `request` | `timeout_ms` and `response_bytes` (CONTRACT-029) |

A run ends in one of three ways:

1. **Done.** Every request reached its last page. `more` is false.
2. **Stopped early.** A request reached `max_pages` with a next page still to come, or the run
   reached `max_items`. The items gathered so far are returned, cut to `max_items`, and `more` is
   true. This is not an error. The application says "brought in the first 256; there is more, so
   narrow it", and the person narrows the request (a shorter date range).
3. **Failed.** Any request fails: a refusal, a non-2xx status, `egress_limit`, `egress_failed` or
   the scope's deadline. The run raises that error with the request's position and page number,
   and returns no items. A half-read list is not passed on as if it were whole.

The items of a run must also fit the hook protocol's message bound (SD-007). Past it the run stops
early, as in case 2.

### 3.6 Audit

Each request a run sends is captured as a call is today: `egress:<connection>`, the method, the
status and the duration. Two fields are added: the run's id and the page number. The run itself is
captured once, with its connection, the number of requests, pages and items, `more`, and the
outcome. Addresses, cursors, query strings, values, headers and bodies are never captured, and
nor is a followed `Link` address.

### 3.7 TypeScript hooks

The capability table (SD-007 §5) gains `connection(id).collect(method, requests, options)`
beside `request`, and `reads().invoke(operation, inputs, options)`. Both are JSON-safe, so the
host does the work and the hook process gets only the result. This is an addition to the table,
so the runner advertises it and an older runner never sees it.

### 3.8 How `umf.connect` maps onto it

| `umf.connect` | Batten |
| --- | --- |
| `operation.paging` `{kind, next, more, param, in, size, start, maxPages}` | `paging` and `max_pages` |
| `operation.items` | `items_at` |
| `operation.each` | one `Request` per value, with `value` |
| request values over the person's rows | `reads().invoke(...)` before the run |
| a run stops at 256 and says there is more | `run.more` |
| the import's mapping reads `each` | each item's `value`, passed to the operation's inputs |

The studio's connector hook does the mapping. It needs no code from each app.

## 4. What it doesn't do

- Parallel requests, or retries of a failed page. The caller decides.
- Following a `Link` header to another host, or to the same host over `http`.
- Writing rows. A run reads. The operation writes, through its write frame.
- Paging a reply the host would have refused as one request (over `response_bytes`). The service
  must be asked for smaller pages.
- Streaming items to the hook as they arrive.

## 5. Alternatives considered

- **Each hook loops over `request`.** It works for cursors, pages and offsets. It can't follow a
  `Link` address, because the application never names a host. Each hook would redo the stopping
  rules and the bounds, and hosts that admit no hook code couldn't import at all.
- **Let the application pass a whole address to `request`, checked against the host.** That's
  simpler, but it lets application code build addresses. The rule that the application gives only
  a path is what keeps a declaration from aiming a credential anywhere else.
- **A stepped worker run (SD-006) that asks for pages one step at a time.** It keeps everything in
  the worker. But it turns every page into a transaction step, and the worker would need to call
  out, which it never does.
- **Paging declared on the connection in settings.** Batten's connection has no operations, and
  CONTRACT-029 leaves the operation shape to `umf.connect`. Paging goes with the call.

## 6. Slices

1. `Connection.collect` on the local host (Python): the four kinds, `each`, the bounds, early stop
   and failure, and audit. Tests: a `Link` to another host or to `http` is refused before
   anything is sent; a cursor in a GraphQL body; a short page ends `page` and `offset`; 25 values
   pass and 26 are `invalid`; 256 items stop the run with `more`; a failure on page 3 returns no
   items; revoking the host between pages stops the next page; no address or cursor appears in
   audit.
2. `reads().invoke` for Python hooks. Tests: a read refused to the person is refused to the hook;
   row policies apply; it can't name a mutation.
3. Both in the TypeScript capability table, and on the Databricks host (same transport, the ledger
   asked per page).

## 7. Depends on

- CONTRACT-029's transport and ledger checks, unchanged.
- SD-007 for the TypeScript table.
- CONTRACT-001's selected execution for `reads()`.

## 8. Open questions

1. Should a run that fails partway return what it gathered, marked failed, so the application can
   bring in the first pages? The studio fails the whole run today.
2. Should a `Retry-After` from the service pause the run, within the scope's deadline, instead of
   failing it?
3. Should `reads()` be its own design, since hooks other than imports will want it?
