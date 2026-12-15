# Batten Tether binding

`novirhyza-batten-tether` binds [Tether](https://pypi.org/project/novirhiza-tether/) to a batten
host (ADR-022). Tether runs the agent loop, the approvals and the session journal; this package
supplies:

- `AliasModel`: Tether's model port served through a declared `batten.model` alias, with its
  ledger grant, budget, identity mode and text-free audit. Bind an agent alias with
  `AliasBinding(model, TetherBackend(port), budget)`, where `port` is Tether's own adapter.
- `operation_tools`: declared operations as Tether tools; each call is one `Host.invoke` as the
  turn's host actor, with a derived UUID key for changes.

It is the only batten package that imports Tether. Install it on its own or with the
`tether` extra of `novirhyza-batten-local`; the base install stays Tether-free.
