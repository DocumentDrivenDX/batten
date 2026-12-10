from pathlib import Path
from types import SimpleNamespace

import pytest
from batten.capabilities import GovernedBindingConfig, HostCapabilities
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.governed import GovernedError, Select, parse_settings, render, source
from batten.governed.databricks import DatabricksSql
from batten.governed.sqlite import SqliteCatalog

TABLE = "main.sales.invoices"
SETTINGS = {
    "governed_data": {
        "sources": [
            {
                "id": "invoices",
                "table": TABLE,
                "access": "write",
                "columns": ["id", "status", "total"],
            },
            {"id": "readonly", "table": TABLE, "access": "read"},
        ]
    }
}
GRANTS = {
    "tok-sam": {TABLE: "write"},
    "tok-kim": {TABLE: "read"},
    "tok-none": {},
}


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status, mutation))


class Tokens:
    async def credential(self, actor):
        return {"sam": "tok-sam", "kim": "tok-kim", "none": "tok-none"}.get(
            actor.subject
        )


def build(tmp_path: Path, who="sam", kind="person", executor=None):
    catalog = SqliteCatalog(tmp_path / "catalog.sqlite3", GRANTS)
    catalog.create_table(
        TABLE, "id TEXT PRIMARY KEY, status TEXT, total REAL, secret TEXT"
    )
    gate, capture = Gate(), Capture()
    caps = HostCapabilities(
        gate,
        capture,
        SETTINGS,
        governed=GovernedBindingConfig(executor or catalog, Tokens()),
    )
    actor = Actor(who, kind=kind)
    scope = ExecutionScope(ArtifactRef("a", "d"), actor, "req-1", 10**9, "l")
    return caps.context(scope), gate, capture


async def test_read_and_write_as_the_person_with_visible_staleness(tmp_path):
    ctx, _, capture = build(tmp_path)
    table = source(ctx, "invoices")
    await table.insert({"id": "inv-1", "status": "open", "total": 10.5})
    await table.insert({"id": "inv-2", "status": "paid", "total": 4})
    result = await table.query(["id", "total"], order_by=["-id"], limit=10)
    assert (result.platform, result.columns) == ("sqlite", ("id", "total"))
    assert result.rows == (("inv-2", 4.0), ("inv-1", 10.5))
    assert result.served_at.tzinfo is not None
    done = await table.update({"status": "paid"}, where={"id": "inv-1"})
    assert done.affected == 1
    (row,) = (await table.query(["status"], where={"id": "inv-1"})).rows
    assert row == ("paid",)
    assert (await table.delete(where={"id": "inv-2"})).affected == 1
    assert ("sam", "governed:write:invoices", "ok", True) in capture.frames
    assert "inv-1" not in repr(capture.frames)


async def test_the_platform_grant_decides_and_service_identities_are_refused(tmp_path):
    ctx, _, _ = build(tmp_path, "kim")
    with pytest.raises(GovernedError, match="source_refused"):  # declared read-only
        await source(ctx, "readonly").insert({"id": "x"})
    with pytest.raises(
        GovernedError, match="permission_denied"
    ):  # declared write, granted read
        await source(ctx, "invoices").insert({"id": "x"})
    assert (await source(ctx, "invoices").query(["id"])).rows == ()
    none, _, _ = build(tmp_path, "none")
    with pytest.raises(GovernedError, match="permission_denied"):
        await source(none, "invoices").query(["id"])
    nobody, _, _ = build(tmp_path, "stranger")
    with pytest.raises(GovernedError, match="permission_denied"):
        await source(nobody, "invoices").query(["id"])
    service, _, capture = build(tmp_path, "sam", kind="batch")
    with pytest.raises(GovernedError, match="permission_denied"):
        await source(service, "invoices").query(["id"])
    assert capture.frames[-1][2] == "permission_denied"


async def test_undeclared_columns_and_bad_requests_never_reach_the_platform(tmp_path):
    class Spy:
        calls = 0

        async def execute(self, credential, operation):
            Spy.calls += 1

    ctx, gate, _ = build(tmp_path, executor=Spy())
    table = source(ctx, "invoices")
    for call in (
        table.query(["secret"]),
        table.query(["id"], where={"secret": "x"}),
        table.query(["id"], order_by=["secret"]),
        table.insert({"secret": "x"}),
    ):
        with pytest.raises(GovernedError, match="source_refused"):
            await call
    for call in (
        table.query(["id; DROP TABLE x"]),
        table.query(["id"], limit=0),
        table.query(["id"], where={"id": {"a": 1}}),
        table.update({"status": "x"}, where={}),
        table.delete(where={}),
        table.insert({}),
    ):
        with pytest.raises(GovernedError, match="invalid_request"):
            await call
    with pytest.raises(GovernedError, match="unknown_source"):
        source(ctx, "other")
    assert Spy.calls == 0
    gate.live = False
    with pytest.raises(GovernedError, match="permission_denied"):
        await table.query(["id"])


async def test_platform_failures_are_unavailable(tmp_path):
    class Down:
        async def execute(self, credential, operation):
            raise OSError("down")

    ctx, *_ = build(tmp_path, executor=Down())
    with pytest.raises(GovernedError, match="unavailable"):
        await source(ctx, "invoices").query(["id"])


def test_render_is_parameterized_and_validates_identifiers():
    def q(name):
        return f"`{name}`"

    sql, params = render(
        Select(TABLE, ("id",), {"id": "a'; --", "n": None}, (("id", True),), 5), q
    )
    assert sql == (
        "SELECT `id` FROM `main`.`sales`.`invoices` WHERE `id` = :w0 AND `n` IS NULL "
        "ORDER BY `id` DESC LIMIT 5"
    )
    assert params == {"w0": "a'; --"}
    with pytest.raises(GovernedError, match="source_refused"):
        render(Select("a.b", ("id",)), q)
    with pytest.raises(GovernedError, match="source_refused"):
        render(Select(TABLE, ("a`b",)), q)


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"sources": "x"},
        {"sources": [{"id": "A", "table": TABLE, "access": "read"}]},
        {"sources": [{"id": "a", "table": "a.b", "access": "read"}]},
        {"sources": [{"id": "a", "table": TABLE, "access": "admin"}]},
        {"sources": [{"id": "a", "table": TABLE, "access": "read", "columns": "id"}]},
        {
            "sources": [
                {"id": "a", "table": TABLE, "access": "read", "columns": ["x y"]}
            ]
        },
        {"sources": [{"id": "a", "table": TABLE, "access": "read", "extra": 1}]},
        {"sources": [{"id": "a", "table": TABLE, "access": "read"}] * 2},
    ],
)
def test_bad_declarations_are_refused(bad):
    with pytest.raises(GovernedError, match="invalid_request"):
        parse_settings(bad)


def test_admission_needs_a_binding():
    with pytest.raises(GovernedError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS)


class FakeApi:
    def __init__(self, response):
        self.response, self.calls = response, []

    def execute_statement(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def response(state="SUCCEEDED", rows=(), columns=(), error=None):
    return SimpleNamespace(
        status=SimpleNamespace(state=state, error=error),
        result=SimpleNamespace(data_array=[list(r) for r in rows]),
        manifest=SimpleNamespace(
            schema=SimpleNamespace(
                columns=[SimpleNamespace(name=n, type_name=t) for n, t in columns]
            )
        ),
    )


async def test_databricks_runs_the_callers_token_and_types_the_rows():
    api = FakeApi(
        response(
            rows=[("inv-1", "10.5", "3", "true", None)],
            columns=[
                ("id", "STRING"),
                ("total", "DECIMAL"),
                ("n", "INT"),
                ("ok", "BOOLEAN"),
                ("x", "STRING"),
            ],
        )
    )
    seen = []
    backend = DatabricksSql(
        lambda token: (seen.append(token), api)[1], "wh-1", lambda n, v: (n, v)
    )
    result = await backend.execute("tok-sam", Select(TABLE, ("id",), {"id": "inv-1"}))
    assert seen == ["tok-sam"] and result.platform == "databricks"
    assert result.rows == (("inv-1", 10.5, 3, True, None),)
    (call,) = api.calls
    assert call["warehouse_id"] == "wh-1" and call["parameters"] == [("w0", "inv-1")]
    assert call["statement"].startswith("SELECT `id` FROM `main`.`sales`.`invoices`")


async def test_databricks_maps_denial_and_failure():
    denied = SimpleNamespace(error_code="PERMISSION_DENIED", message="no")
    for state, error, code in (
        ("FAILED", denied, "permission_denied"),
        ("FAILED", SimpleNamespace(error_code="X", message="y"), "unavailable"),
        ("CANCELED", None, "unavailable"),
    ):
        backend = DatabricksSql(
            lambda t, s=state, e=error: FakeApi(response(s, error=e)),
            "w",
            lambda n, v: v,
        )
        with pytest.raises(GovernedError, match=code):
            await backend.execute("t", Select(TABLE, ("id",)))
