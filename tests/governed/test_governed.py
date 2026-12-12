from pathlib import Path
from types import SimpleNamespace

import pytest
from batten.capabilities import GovernedBindingConfig, HostCapabilities
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.governed import GovernedError, Select, parse_settings, render, source
from batten.governed.databricks import DatabricksSql
from batten.governed.sqlite import SqliteCatalog
from batten.settings import WAREHOUSE, SettingsError, check_setting
from batten.settings.sqlite import SqliteSettings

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


def _rows():
    return response(rows=[("inv-1",)], columns=[("id", "STRING")])


def _sql(api, store, *offered, default="wh-1"):
    return DatabricksSql(
        lambda token, api=api: api,
        default,
        lambda name, value: (name, value),
        offered=offered or (default,),
        choices=store,
    )


async def test_a_choice_survives_for_the_same_person(tmp_path):
    path = tmp_path / "settings.sqlite3"
    store = SqliteSettings(path, "example.app")
    api = FakeApi(_rows())
    ctx, _, capture = build(tmp_path, executor=_sql(api, store, "wh-1", "wh-2"))
    await ctx.catalog().choose_warehouse("wh-2")
    assert api.calls == []
    await source(ctx, "invoices").query(["id"])
    assert api.calls[-1]["warehouse_id"] == "wh-2"
    again = FakeApi(_rows())
    reopened = SqliteSettings(path, "example.app")
    ctx2, *_ = build(tmp_path, executor=_sql(again, reopened, "wh-1", "wh-2"))
    await source(ctx2, "invoices").query(["id"])
    assert again.calls[-1]["warehouse_id"] == "wh-2"
    assert await SqliteSettings(path, "other.app").get("sam", WAREHOUSE) is None
    assert ("sam", "governed:choose:warehouse", "ok", True) in capture.frames


async def test_two_people_keep_different_warehouses(tmp_path):
    store = SqliteSettings(tmp_path / "settings.sqlite3", "example.app")
    sam_api, kim_api = FakeApi(_rows()), FakeApi(_rows())
    sam, *_ = build(
        tmp_path, "sam", executor=_sql(sam_api, store, "wh-1", "wh-2", "wh-3")
    )
    kim, *_ = build(
        tmp_path, "kim", executor=_sql(kim_api, store, "wh-1", "wh-2", "wh-3")
    )
    await sam.catalog().choose_warehouse("wh-2")
    await kim.catalog().choose_warehouse("wh-3")
    await source(sam, "invoices").query(["id"])
    await source(kim, "invoices").query(["id"])
    assert sam_api.calls[-1]["warehouse_id"] == "wh-2"
    assert kim_api.calls[-1]["warehouse_id"] == "wh-3"


async def test_a_warehouse_outside_the_offer_sends_no_sql(tmp_path):
    store = SqliteSettings(tmp_path / "settings.sqlite3", "example.app")
    api = FakeApi(_rows())
    ctx, *_ = build(tmp_path, executor=_sql(api, store, "wh-1", "wh-2", "wh-3"))
    with pytest.raises(GovernedError, match="choose a warehouse the operator offers"):
        await ctx.catalog().choose_warehouse("wh-nope")
    assert api.calls == []
    assert await store.get("sam", WAREHOUSE) is None
    await ctx.catalog().choose_warehouse("wh-3")
    fresh = FakeApi(_rows())
    later, *_ = build(tmp_path, executor=_sql(fresh, store, "wh-1", "wh-2"))
    with pytest.raises(GovernedError, match="choose a warehouse the operator offers"):
        await source(later, "invoices").query(["id"])
    assert fresh.calls == []


async def test_no_stored_choice_uses_the_default_warehouse(tmp_path):
    store = SqliteSettings(tmp_path / "settings.sqlite3", "example.app")
    api = FakeApi(_rows())
    ctx, *_ = build(tmp_path, executor=_sql(api, store, "wh-1", "wh-2"))
    await source(ctx, "invoices").query(["id"])
    assert api.calls[-1]["warehouse_id"] == "wh-1"


async def test_a_batch_actor_cannot_store_a_choice(tmp_path):
    store = SqliteSettings(tmp_path / "settings.sqlite3", "example.app")
    api = FakeApi(_rows())
    ctx, _, capture = build(
        tmp_path, "sam", kind="batch", executor=_sql(api, store, "wh-1", "wh-2")
    )
    with pytest.raises(GovernedError, match="permission_denied"):
        await ctx.catalog().choose_warehouse("wh-2")
    assert await store.get("sam", WAREHOUSE) is None
    assert capture.frames[-1][2] == "permission_denied"
    assert api.calls == []


async def test_one_warehouse_refuses_a_choice_and_keeps_the_persons_token(tmp_path):
    api = FakeApi(_rows())
    seen = []
    backend = DatabricksSql(
        lambda token: (seen.append(token), api)[1],
        "wh-1",
        lambda name, value: (name, value),
    )
    ctx, *_ = build(tmp_path, executor=backend)
    with pytest.raises(GovernedError, match="does not store a choice"):
        await ctx.catalog().choose_warehouse("wh-2")
    await source(ctx, "invoices").query(["id"])
    assert seen == ["tok-sam"]
    assert api.calls[-1]["warehouse_id"] == "wh-1"


async def test_a_choice_does_not_replace_the_platform_grant(tmp_path):
    denied = SimpleNamespace(error_code="PERMISSION_DENIED", message="no")
    api = FakeApi(response("FAILED", error=denied))
    seen = []
    store = SqliteSettings(tmp_path / "settings.sqlite3", "example.app")
    backend = DatabricksSql(
        lambda token: (seen.append(token), api)[1],
        "wh-1",
        lambda name, value: (name, value),
        offered=("wh-1", "wh-2"),
        choices=store,
    )
    ctx, *_ = build(tmp_path, executor=backend)
    await ctx.catalog().choose_warehouse("wh-2")
    with pytest.raises(GovernedError, match="permission_denied"):
        await source(ctx, "invoices").query(["id"])
    assert seen == ["tok-sam"]
    assert api.calls[-1]["warehouse_id"] == "wh-2"


async def test_a_malformed_warehouse_id_is_not_a_choice(tmp_path):
    store = SqliteSettings(tmp_path / "settings.sqlite3", "example.app")
    api = FakeApi(_rows())
    ctx, *_ = build(tmp_path, executor=_sql(api, store, "wh-1", "wh-2"))
    for bad in ("", "wh 2", "w" * 129):
        with pytest.raises(GovernedError, match="invalid_request"):
            await ctx.catalog().choose_warehouse(bad)
    assert api.calls == []
    assert await store.get("sam", WAREHOUSE) is None


async def test_a_choice_needs_the_persons_token(tmp_path):
    store = SqliteSettings(tmp_path / "settings.sqlite3", "example.app")
    api = FakeApi(_rows())
    ctx, *_ = build(tmp_path, "stranger", executor=_sql(api, store, "wh-1", "wh-2"))
    with pytest.raises(GovernedError, match="permission_denied"):
        await ctx.catalog().choose_warehouse("wh-2")
    assert await store.get("stranger", WAREHOUSE) is None
    assert api.calls == []


async def test_a_picker_reads_the_offer_and_a_removed_choice(tmp_path):
    store = SqliteSettings(tmp_path / "settings.sqlite3", "example.app")
    ctx, *_ = build(
        tmp_path, executor=_sql(FakeApi(_rows()), store, "wh-1", "wh-2", "wh-3")
    )
    await ctx.catalog().choose_warehouse("wh-3")
    fresh = FakeApi(_rows())
    later, _, capture = build(tmp_path, executor=_sql(fresh, store, "wh-1", "wh-2"))
    assert await later.catalog().warehouses() == (("wh-1", "wh-2"), "wh-3")
    assert fresh.calls == []
    assert ("sam", "governed:warehouses", "ok", False) in capture.frames
    plain, *_ = build(tmp_path)
    assert await plain.catalog().warehouses() == ((), None)


async def test_a_long_forwarded_subject_can_choose(tmp_path):
    email = "e" * 251 + "@x.co"
    person = "user:" + email
    assert len(email.encode()) == 256 and len(person.encode()) == 261
    check_setting(person, WAREHOUSE, "wh-2")
    with pytest.raises(SettingsError):
        check_setting("p" * 262, WAREHOUSE, "wh-1")
    store = SqliteSettings(tmp_path / "settings.sqlite3", "example.app")
    api = FakeApi(_rows())
    backend = _sql(api, store, "wh-1", "wh-2")
    await backend.choose(person, "wh-2")
    await backend.execute("tok", Select(TABLE, ("id",)), person=person)
    assert api.calls[-1]["warehouse_id"] == "wh-2"
