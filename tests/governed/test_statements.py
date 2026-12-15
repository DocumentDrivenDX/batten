"""Named statements and the grants report (CONTRACT-017), on the local SQLite catalog."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from batten.capabilities import GovernedBindingConfig, HostCapabilities
from batten.capabilities import permission_drafts as drafts
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.governed import (
    GovernedError,
    NamedRead,
    SourceSpec,
    Statement,
    parse_statements,
    source,
    statement,
)
from batten.governed.databricks import DatabricksSql
from batten.governed.sqlite import SqliteCatalog

ORDERS, CUSTOMERS = "main.sales.orders", "main.sales.customers"
SOURCES = [
    {
        "id": "orders",
        "table": ORDERS,
        "access": "read",
        "columns": ["id", "customer", "total"],
    },
    {"id": "customers", "table": CUSTOMERS, "access": "write"},
]
TEXT = (
    "SELECT c.region, SUM(o.total) AS total FROM {orders} AS o "
    "JOIN {customers} AS c ON c.id = o.customer "
    "WHERE o.total >= :least GROUP BY c.region ORDER BY c.region"
)
GRANTS = {
    "tok-sam": {ORDERS: "read", CUSTOMERS: "write"},
    "tok-kim": {ORDERS: "read"},
}


def settings(text=TEXT, parameters=None, **extra):
    item = {
        "id": "by-region",
        "text": text,
        "parameters": {"least": "number"} if parameters is None else parameters,
        **extra,
    }
    return {"governed_data": {"sources": SOURCES, "statements": [item]}}


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((operation, status, mutation))


class Tokens:
    async def credential(self, actor):
        return {"sam": "tok-sam", "kim": "tok-kim"}.get(actor.subject)


async def build(tmp_path: Path, declared, who="sam", kind="person", executor=None):
    catalog = SqliteCatalog(tmp_path / "catalog.sqlite3", GRANTS)
    catalog.create_table(ORDERS, "id TEXT, customer TEXT, total REAL, secret TEXT")
    catalog.create_table(CUSTOMERS, "id TEXT, region TEXT")
    catalog.create_table("main.hr.salaries", "id TEXT, pay REAL")
    capture = Capture()
    caps = HostCapabilities(
        Gate(),
        capture,
        declared,
        governed=GovernedBindingConfig(executor or catalog, Tokens()),
    )
    scope = ExecutionScope(
        ArtifactRef("a", "d"), Actor(who, kind=kind), "req-1", 10**9, "l"
    )
    return caps.context(scope), capture, tmp_path / "catalog.sqlite3"


def fill(path: Path) -> None:
    import sqlite3

    with sqlite3.connect(path) as db:
        db.executemany(
            'INSERT INTO "main__sales__orders" VALUES (?, ?, ?, ?)',
            [("o1", "c1", 5, "x"), ("o2", "c1", 7, "x"), ("o3", "c2", 9, "x")],
        )
        db.executemany(
            'INSERT INTO "main__sales__customers" VALUES (?, ?)',
            [("c1", "east"), ("c2", "west")],
        )


async def test_a_statement_joins_and_aggregates_as_the_person(tmp_path):
    ctx, capture, path = await build(tmp_path, settings())
    fill(path)
    result = await statement(ctx, "by-region").run({"least": 6})
    assert result.columns == ("region", "total")
    assert result.rows == (("east", 7.0), ("west", 9.0))
    assert not result.truncated
    assert capture.frames[-1] == ("governed:statement:by-region", "ok", False)
    with pytest.raises(GovernedError, match="unknown_statement"):
        statement(ctx, "other")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"text": "SELECT o.secret FROM {orders} AS o"}, "invalid_request"),
        ({"sources": ("orders",)}, "invalid_request"),
        ({"parameters": {}}, "invalid_request"),
        ({"limit": 1000}, "invalid_request"),
        ({"id": "other"}, "unknown_statement"),
    ],
)
async def test_only_the_declared_statement_of_an_id_runs(tmp_path, change, code):
    ctx, capture, path = await build(tmp_path, settings())
    fill(path)
    catalog = ctx.catalog()
    forged = replace(catalog.statement("by-region").spec, **change)
    with pytest.raises(GovernedError, match=code):
        await Statement(catalog, forged).run({"least": 0})
    with pytest.raises(GovernedError, match=code):
        await catalog.run_statement(forged, {"least": 0})
    assert capture.frames == []


async def test_execution_binds_the_values_itself_and_the_declaration_is_fixed(tmp_path):
    ctx, _, _ = await build(tmp_path, settings())
    spec = ctx.catalog().statement("by-region").spec
    with pytest.raises(GovernedError, match="invalid_request"):
        await ctx.catalog().run_statement(spec, {"least": "0"})
    with pytest.raises(TypeError):
        spec.parameters["least"] = "string"


async def test_the_declared_limit_bounds_the_rows_and_says_so(tmp_path):
    ctx, _, path = await build(tmp_path, settings(limit=1))
    fill(path)
    result = await statement(ctx, "by-region").run({"least": 0})
    assert (len(result.rows), result.truncated) == (1, True)


async def test_every_source_needs_the_persons_grant_and_a_person(tmp_path):
    kim, _, _ = await build(tmp_path, settings(), "kim")
    with pytest.raises(GovernedError, match="permission_denied"):
        await statement(kim, "by-region").run({"least": 0})
    batch, _, _ = await build(tmp_path, settings(), kind="batch")
    with pytest.raises(GovernedError, match="permission_denied"):
        await statement(batch, "by-region").run({"least": 0})
    with pytest.raises(GovernedError, match="permission_denied"):
        await batch.catalog().grants()


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"least": "1"},
        {"least": True},
        {"least": float("nan")},
        {"least": 1, "x": 1},
    ],
)
async def test_values_must_match_the_declared_parameters(tmp_path, values):
    ctx, _, _ = await build(tmp_path, settings())
    with pytest.raises(GovernedError, match="invalid_request"):
        await statement(ctx, "by-region").run(values)


@pytest.mark.parametrize(
    "text",
    [
        "DELETE FROM {orders}",
        "WITH x AS (SELECT 1) SELECT * FROM {orders}",
        "SELECT * FROM main.hr.salaries",
        "SELECT * FROM {orders} AS o JOIN salaries AS s ON s.id = o.id",
        "SELECT * FROM {orders}; DROP TABLE x",
        "SELECT * FROM {orders} -- note",
        "SELECT `id` FROM {orders}",
        "SELECT '{orders}' FROM {orders}",
        "SELECT id FROM {orders} WHERE id = :missing",
        "SELECT 1",
        "SELECT id FROM {orders} WHERE id = 'open",
    ],
)
def test_text_that_is_not_a_plain_read_is_refused_at_admission(text):
    with pytest.raises(GovernedError, match="invalid_request"):
        parse_statements(settings(text, {})["governed_data"])


def test_a_statement_needs_declared_sources_and_parameters_it_uses():
    with pytest.raises(GovernedError, match="unknown_source"):
        parse_statements(settings("SELECT * FROM {payroll}", {})["governed_data"])
    with pytest.raises(GovernedError, match="invalid_request"):
        parse_statements(
            settings("SELECT id FROM {orders}", {"x": "string"})["governed_data"]
        )
    (found,) = parse_statements(
        settings(
            "SELECT total::int FROM {orders} WHERE id <> ':no' AND id = :id",
            {"id": "string"},
        )["governed_data"]
    )
    assert (found.sources, found.limit) == (("orders",), 100)


@pytest.mark.parametrize(
    "text",
    [
        # What the text check does not catch, the local catalog refuses when it runs.
        "SELECT * FROM {orders} AS o, main__hr__salaries AS s",
        "SELECT * FROM {orders} AS o, sqlite_master AS s",
        # A column outside `columns`.
        "SELECT o.secret FROM {orders} AS o",
    ],
)
async def test_the_local_catalog_refuses_what_is_not_declared(tmp_path, text):
    ctx, _, _ = await build(tmp_path, settings(text, {}))
    with pytest.raises(GovernedError, match="source_refused"):
        await statement(ctx, "by-region").run()


def test_the_permission_request_carries_the_exact_text_and_tables():
    def asked(declared):
        return {d.key: d.params for d in drafts(declared)}

    params = asked(settings())["governed/statement/by-region"]
    assert params["text"] == TEXT
    assert params["tables"] == {"orders": ORDERS, "customers": CUSTOMERS}
    changed = asked(settings(TEXT + " DESC"))["governed/statement/by-region"]
    assert changed != params


async def test_the_grants_report_repeats_the_platform(tmp_path):
    sam, _, _ = await build(tmp_path, settings())
    report = await sam.catalog().grants()
    assert report.platform == "sqlite"
    assert report.sources == {"orders": "read", "customers": "write"}
    assert report.statements == {"by-region": "read"}
    kim, _, _ = await build(tmp_path, settings(), "kim")
    report = await kim.catalog().grants()
    assert report.sources == {"orders": "read", "customers": "none"}
    assert report.statements == {"by-region": "none"}


async def test_a_platform_that_does_not_report_leaves_everything_unknown(tmp_path):
    class Silent:
        async def execute(self, credential, operation):
            raise AssertionError("a report runs no statement")

    ctx, _, _ = await build(tmp_path, settings(), executor=Silent())
    report = await ctx.catalog().grants()
    assert report.sources == {"orders": "unknown", "customers": "unknown"}
    assert report.statements == {"by-region": "unknown"}


async def test_databricks_gets_the_rendered_text_the_values_and_the_row_limit():
    sent = {}

    class Api:
        def execute_statement(self, **call):
            sent.update(call)
            column = SimpleNamespace(name="id", type_name="STRING")
            return SimpleNamespace(
                status=SimpleNamespace(state="SUCCEEDED"),
                manifest=SimpleNamespace(
                    schema=SimpleNamespace(columns=[column]), truncated=True
                ),
                result=SimpleNamespace(data_array=[["o1"]]),
            )

    sql = DatabricksSql(lambda token: Api(), "wh", lambda n, v: (n, v))
    read = NamedRead(
        "SELECT o.id FROM {orders} AS o WHERE o.id = :id",
        (SourceSpec("orders", ORDERS, "read", ("id",)),),
        {"id": "o1"},
        5,
    )
    result = await sql.execute("tok", read)
    assert sent["statement"] == (
        "SELECT o.id FROM (SELECT `id` FROM `main`.`sales`.`orders`) AS o "
        "WHERE o.id = :id"
    )
    assert (sent["parameters"], sent["row_limit"]) == ([("id", "o1")], 5)
    assert (result.rows, result.truncated) == ((("o1",),), True)


async def test_sources_without_statements_are_unchanged(tmp_path):
    ctx, _, path = await build(tmp_path, {"governed_data": {"sources": SOURCES}})
    fill(path)
    assert (await source(ctx, "orders").query(["id"], limit=1)).rows == (("o1",),)
