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
    - id: SD-007
      kind: informed_by
---

# SD-026: Following a service's next page from a hook

**Status**: Proposed. Nothing in it is built. It is a small additive change to network egress
(`batten.network.egress/1`, CONTRACT-029). The `network-egress` entry of the service inventory lists it
as a gap.

## 1. Why

Most list APIs answer a page at a time. An import has to follow them: a `Link` header (GitHub), a cursor, a
page number or an offset. The first consumer is UX Builder Studio, whose apps import from other services.

A hook can already do nearly all of this. `Connection.request` takes a path and a query, and the reply's
headers reach both Python and TypeScript hooks. So a hook can read `rel="next"`, check that its host is the
connection's, and send its path and query back. The host still fixes where the request goes. Tried on
`Connection` with a stand-in transport, a `Link` address was followed this way.

Two things get in the way:

1. **A query with a repeated name is changed.** `query` is a mapping, so `label=bug&label=urgent` becomes
   `label=urgent`. The next page then answers a different question, and nothing says so. (A Python hook can
   pass a list of pairs, which works but is not in the type or the contract. A TypeScript hook cannot.)
2. **A repeated reply header loses all but its last line.** The transport builds a mapping from the reply's
   headers. A service that sends `rel="next"` and `rel="last"` as two `Link` headers would look like it has no
   next page, and the import would stop early without an error.

## 2. Design

### 2.1 A query as text

`query` on `Connection.request` also accepts a string:

```python
await github.request("GET", next.path, query=next.query)
```

- It is sent as it is, after `?`. It is not decoded or encoded again.
- It follows the rule that a public fetch's query already follows (CONTRACT-029, public fetch, rule 6):
  printable ASCII, with no `#`, and at most 8,192 characters. Anything else is `invalid_request`, before
  anything is sent.
- The mapping form is unchanged. The path still refuses `?`, so there is one place for a query.

The TypeScript table's `request` takes the same: `query` may be an object of strings or a string.

### 2.2 Repeated reply headers

When a reply repeats a header, the values are joined with `, ` in the order they came, as RFC 9110 section
5.3 allows. `Set-Cookie` cannot be joined, and keeps its last value as today. The rule that refuses two
`Location` headers is unchanged.

### 2.3 What stays with the hook

Which paging rule to use, when to stop, how many pages and items to take, and one call for each of several
values. These differ by service and need no authority. A small library can hold them; the studio's connector
code is the first.

A hook must check a next address before it uses it: `https`, and the same host as the connection's. If it does
not, the request still goes only to the connection's host, because a hook never names one. The harm is a wrong
answer, not a credential sent elsewhere. Header names should be compared without regard to case.

## 3. What does not change

Every request in a loop is a request like any other: the approved host, port 443, the public-address rule,
declared methods, no `Authorization` or `Cookie` from the application, its own time and size limits, and its own
audit entry without the query. **The permission ledger is asked for each one**, so revoking a host stops the
next page. The time limit of the call bounds the whole loop.

## 4. Later, as its own design: reading rows as the person

An import often calls a service once for each row the person chose, such as their repositories. A hook has no
way to read those rows as the person. That is worth having, but it is not about egress, and it needs its own
answers on presence, on audit and on what a scheduled job may read. It is also a different thing from
the *reads a hook answers*, `reads` in `capabilities.json`
([#106](https://github.com/DocumentDrivenDX/batten/pull/106)): there a hook **is** the read, and here a hook
would **call** one. The later design should use another name.

## 5. Alternatives considered

- **`Connection.collect`, paging in the host.** An earlier version of this design: four paging kinds, JSON
  pointers into bodies, one call per value, and three bounds. It put a paging library inside the security
  boundary for things a hook can do.
- **Let a hook give a whole address, checked against the host.** It saves the hook one check, but it ends the
  simple rule that an application never names a host.
- **A list of pairs for `query`.** It fixes repeated names. But decoding and encoding a next address again can
  change it, and some services sign or compare theirs.

## 6. Slices

1. Both changes, on every host at once, since they are in the shared client and transport. They amend
   CONTRACT-029. Tests: a followed `Link` with a repeated name arrives unchanged; a query with a space, a
   control character, `#` or non-ASCII is refused before anything is sent; two `Link` headers both arrive;
   two `Location` headers are still refused; the query never appears in audit.
2. `query` as a string in the TypeScript table, under the table's version rule (SD-007).

## 7. Open questions

1. **Should the operator be able to limit the requests one call may send?** Recommended: not now. The call's time
   limit already bounds it, and each request is approved and audited. Add it if a service complains.
2. **Should Batten ship the paging library?** Recommended: no. It stays with the consumer until a second one wants
   it.
