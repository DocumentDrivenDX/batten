"""The stores binding and the ledger rules of the deployed Databricks host, with fakes only.

Nothing here ran against a Databricks workspace; the PostgreSQL cases are in `tests/stores`."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from batten.capabilities import ModelBindingConfig
from batten.capabilities.compose import LateGate
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    NoCredentials,
    check_bindings,
    compose_capabilities,
    effective_bindings,
    model_binding,
    with_ledger,
)
from batten.hosting.databricks._deployment import installed_cohort
from batten.hosting.databricks._stores import components_of, ledger_key, needs_key
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.model import AliasBinding, Budget, Reply, Request
from batten.permissions import Approver, Ledger, PermissionsError, Policy
from batten.postgres import ConnectionSource, SourceSettings, StoreFamily
from batten.postgres.model import PostgresSpend
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from test_databricks_capabilities import (
    CAPABILITIES,
    Api,
    DurableStore,
    Provider,
    bindings,
    deploy,
)
from test_databricks_jobs_deployment import JOBS, Log

OPS = Approver("ops", frozenset({"operator"}))
STORES = {
    "schema": "batten_store",
    "components": ["permissions"],
    "sharesApplicationData": True,
}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


QUEUE = {
    "interface": "batten.messaging.channels/1",
    "resource": "reviews",
    "mode": "queue",
    "subscriptions": ["work"],
    "profiles": ["review-json-v1"],
    "operations": ["publish", "receive", "ack"],
    "features": ["idempotent_publish"],
}


class Echo:
    async def complete(self, request: Request) -> Reply:
        return Reply("ok", 1, 1)


def declared(**changes: object) -> dict[str, object]:
    return {**CAPABILITIES, "stores": {**STORES, **changes}}


def family() -> StoreFamily:
    source = ConnectionSource(SourceSettings("host=unused"))
    return StoreFamily(source, "example.app")


def test_the_cohort_names_the_connection_pool() -> None:
    names = installed_cohort.__code__.co_consts
    assert any("psycopg-pool" in item for item in names if isinstance(item, tuple))


def test_a_composed_release_admits_the_stores_binding(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, declared())
    assert deployment.stores == StoresPlan("batten_store", ("permissions",))
    assert needs_key(deployment)


def test_the_stores_binding_may_name_a_schema_for_agent_sessions(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, declared(agent={"schema": "batten_agent"}))
    assert deployment.stores == StoresPlan(
        "batten_store", ("permissions",), agent_schema="batten_agent"
    )


def test_the_stores_binding_follows_the_jobs_bindings(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, declared(), JOBS)
    assert deployment.jobs is not None and deployment.stores is not None


@pytest.mark.parametrize(
    "changes",
    [
        {"resource": "postgres:other/db"},
        {"sharesApplicationData": False},
        {"schema": "app_data"},
        {"schema": "public"},
        {"schema": "batten_guard"},
        {"schema": "pg_catalog"},
        {"schema": "Bad-Name"},
        {"components": []},
        {"components": ["nope"]},
        {"components": ["permissions", "permissions"]},
        {"components": "permissions"},
        {"extra": 1},
        {"agent": {}},
        {"agent": "batten_agent"},
        {"agent": {"schema": "batten_store"}},
        {"agent": {"schema": "app_data"}},
        {"agent": {"schema": "Bad-Name"}},
        {"agent": {"schema": "batten_agent", "extra": 1}},
    ],
)
def test_a_stores_binding_that_is_not_exactly_approved_is_refused(
    tmp_path: Path, changes: dict[str, object]
) -> None:
    with pytest.raises(ValueError):
        deploy(tmp_path, declared(**changes))


def test_sharing_must_be_stated(tmp_path: Path) -> None:
    settings = {k: v for k, v in STORES.items() if k != "sharesApplicationData"}
    with pytest.raises(ValueError):
        deploy(tmp_path, {**CAPABILITIES, "stores": settings})


def test_a_release_that_is_not_composed_takes_no_stores_binding(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exactly the declared bindings"):
        deploy(tmp_path, {"stores": STORES})


def test_the_ledger_comes_from_the_family_or_the_operator_never_both_or_neither(
    tmp_path: Path,
) -> None:
    api = Api()
    declaring = deploy(tmp_path, declared())
    operator, _ = bindings(api)
    with pytest.raises(ValueError, match="two permission ledgers"):
        check_bindings(declaring, operator)
    check_bindings(declaring, DatabricksBindings(hooks=operator.hooks))
    keys = LedgerKeys(b"k" * 32)
    built = with_ledger(DatabricksBindings(hooks=operator.hooks), family(), keys)
    assert built is not None
    check_bindings(declaring, built)  # the host's own ledger is the one declared ledger
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    plain = deploy(plain_dir)
    with pytest.raises(ValueError, match="durable permission ledger"):
        check_bindings(plain, DatabricksBindings(hooks=operator.hooks))
    check_bindings(plain, operator)


def test_a_release_with_no_hooks_starts_without_operator_code(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, {"secrets": {"purposes": []}, "stores": STORES})
    assert deployment.composed and not deployment.hooks
    made = effective_bindings(deployment, None, ("dana",))
    assert made is not None and made.authors == ("dana",) and made.ledger is None
    kept, _ = bindings(Api())
    assert effective_bindings(deployment, kept) is kept
    hooked_dir = tmp_path / "hooked"
    hooked_dir.mkdir()
    hooked = deploy(hooked_dir, declared())
    assert effective_bindings(hooked, None) is None  # hooks need operator code


def test_with_ledger_builds_the_postgres_store_only_when_none_was_given() -> None:
    keys = LedgerKeys(b"k" * 32)
    built = with_ledger(DatabricksBindings(), family(), keys)
    assert built is not None and isinstance(built.ledger, PostgresEventStore)
    assert getattr(built.ledger, "durable", False) is True
    own = DatabricksBindings(DurableStore())
    assert with_ledger(own, family(), keys) is own
    with pytest.raises(ValueError, match="BATTEN_LEDGER_KEY"):
        with_ledger(DatabricksBindings(), family(), None)


def test_the_key_is_base64url_of_at_least_32_bytes() -> None:
    good = base64.urlsafe_b64encode(b"x" * 32).decode().rstrip("=")
    assert ledger_key(good) == b"x" * 32
    for bad in ("!!!", base64.urlsafe_b64encode(b"x" * 31).decode()):
        with pytest.raises(ValueError, match="BATTEN_LEDGER_KEY") as caught:
            ledger_key(bad)
        assert bad not in str(caught.value)


def test_components_the_host_cannot_build_are_refused_before_serving(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, declared(components=["permissions", "graph"]))
    with pytest.raises(ValueError, match="store component not available: graph"):
        components_of(deployment)
    ready = deploy(tmp_path, declared())
    assert [c.name for c in components_of(ready)] == ["permissions"]


async def test_the_authors_the_host_records_cannot_approve_the_request(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, CAPABILITIES)
    store = DurableStore()
    ready, _ = bindings(Api(), store)
    authored = DatabricksBindings(
        store, hooks=ready.hooks, governed=ready.governed, authors=("ops",)
    )
    args = (NoCredentials(), Log(), Provider(), LateGate())
    with pytest.raises(PermissionsError, match="permission_pending"):
        await compose_capabilities(deployment, authored, *args)
    ledger = Ledger(store, Policy())
    (item,) = await ledger.pending(OPS)
    assert "ops" in item.request.authors and "databricks-host" in item.request.authors
    with pytest.raises(PermissionsError, match="approval_self"):
        await ledger.decide(
            item.request.id,
            "approve",
            OPS,
            decision_id="d",
            expected_version=item.version,
        )
    other = Approver("someone-else", frozenset({"operator"}))
    await ledger.decide(
        item.request.id,
        "approve",
        other,
        decision_id="d2",
        expected_version=item.version,
    )


@pytest.mark.integration
async def test_the_host_opens_the_family_only_after_provisioning(
    tmp_path: Path, pg_server, new_database
) -> None:
    from batten.hosting.databricks._stores import provision_stores, store_family
    from pgsupport import LOGIN, PROVISIONER

    deployment = deploy(tmp_path, declared())
    database = new_database(False)
    runtime = pg_server.conninfo(LOGIN, database)
    with pytest.raises(ValueError, match="store"):
        async with store_family(deployment, runtime):
            raise AssertionError("must not open before provisioning")
    admin = pg_server.conninfo(PROVISIONER, database)
    assert await provision_stores(deployment, admin, [LOGIN]) == {"permissions": 1}
    async with store_family(deployment, runtime) as opened:
        assert opened is not None and opened.scope == deployment.artifact.id
        built = with_ledger(DatabricksBindings(), opened, LedgerKeys(b"k" * 32))
        assert built is not None and built.ledger is not None
        ledger = Ledger(built.ledger, Policy())
        await ledger.submit("app", "r1", "a" * 64, [], requested_by="host")
        assert await ledger.verify()


def test_vector_and_services_are_built_only_from_the_declared_components(
    tmp_path: Path,
) -> None:
    from batten.hosting.databricks._capabilities import _services, _vector
    from batten.hosting.databricks._services import ServicesBinding
    from batten.postgres.services import PostgresBindingStore
    from batten.postgres.vector import PostgresVectorStore
    from batten.services import Catalog

    plain = deploy(tmp_path, declared())
    full = deploy(tmp_path, declared(components=["permissions", "services", "vector"]))
    given = DatabricksBindings(
        services=ServicesBinding(Catalog(), "prod", lambda a: True, lambda s, e: True)
    )
    assert [c.name for c in components_of(full)] == [
        "permissions",
        "services",
        "vector",
    ]
    assert _vector(plain, given, family()) is None
    assert _services(plain, given, family()) is None
    assert _vector(full, given, None) is None
    built = _vector(full, given, family())
    assert built is not None and isinstance(built.backend, PostgresVectorStore)
    config = _services(full, given, family())
    assert config is not None and isinstance(config.store, PostgresBindingStore)
    assert _services(full, DatabricksBindings(), family()) is None  # no catalog


def test_the_catalog_file_is_pinned_by_its_sha256(tmp_path: Path) -> None:
    import hashlib

    from batten.hosting.databricks._services import load_catalog
    from batten.services import ServicesError

    path = tmp_path / "catalog.json"
    path.write_text('{"applications": []}')
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    assert load_catalog(path, pin).applications == ()
    path.write_text('{"applications": [ ]}')  # one byte differs
    with pytest.raises(ServicesError, match="artifact_invalid"):
        load_catalog(path, pin)


@pytest.mark.parametrize(
    ("name", "interface"),
    [
        ("vector_search", "batten.search.vector"),
        ("service_binding", "batten.services.binding"),
    ],
)
def test_vector_search_and_service_binding_requirements_are_admitted(
    name: str, interface: str
) -> None:
    from batten.hosting.databricks._deployment import REQUIREMENT, job_requirements

    entry = {
        "id": name,
        "interface": {"id": interface, "version": "1"},
        "required": True,
        "settings": {name: {}},
    }
    assert set(job_requirements([REQUIREMENT, entry])) == {name}


def test_messaging_needs_the_stores_binding_to_list_it(tmp_path: Path) -> None:
    unlisted = deploy(tmp_path, {**declared(), "messaging": [QUEUE]})
    with pytest.raises(ValueError, match="messaging requires the stores binding"):
        check_bindings(unlisted, DatabricksBindings(hooks=bindings(Api())[0].hooks))
    listed_dir = tmp_path / "listed"
    listed_dir.mkdir()
    listed = deploy(
        listed_dir,
        {**declared(components=["permissions", "messaging"]), "messaging": [QUEUE]},
    )
    assert [c.name for c in components_of(listed)] == ["permissions", "messaging"]


@pytest.mark.integration
async def test_the_host_builds_the_messaging_store_from_the_family(
    tmp_path: Path, pg_server, new_database
) -> None:
    from batten.hosting.databricks._capabilities import MessagingOperator, _messaging
    from batten.hosting.databricks._stores import provision_stores, store_family
    from batten.messaging import Limits
    from batten.messaging.codecs import JsonUtf8Codec
    from batten.postgres.messaging import PostgresMessageStore
    from pgsupport import LOGIN, PROVISIONER

    deployment = deploy(
        tmp_path,
        {**declared(components=["permissions", "messaging"]), "messaging": [QUEUE]},
    )
    database = new_database(False)
    admin = pg_server.conninfo(PROVISIONER, database)
    await provision_stores(deployment, admin, [LOGIN])
    operator = MessagingOperator(
        {"review-json-v1": JsonUtf8Codec()}, frozenset({"bad-input"}), Limits()
    )
    async with store_family(deployment, pg_server.conninfo(LOGIN, database)) as opened:
        assert opened is not None
        assert await _messaging(deployment, DatabricksBindings(), opened) is None
        mine = DatabricksBindings(messaging=operator)
        built = await _messaging(deployment, mine, opened)
        assert built is not None and isinstance(built.store, PostgresMessageStore)
        assert built.reason_codes == {"bad-input"}
        assert await _messaging(deployment, mine, opened) is not None  # idempotent


def test_several_warehouses_need_the_settings_store(tmp_path: Path) -> None:
    from batten.governed.databricks import DatabricksSql
    from batten.hosting.databricks._stores import with_settings

    sql = DatabricksSql(
        lambda _token: None,
        "wh-1",
        lambda _name, _value: None,
        offered=("wh-1", "wh-2"),
    )
    plain = deploy(tmp_path, declared())
    with pytest.raises(ValueError, match="settings"):
        with_settings(DatabricksBindings(governed=sql), plain, family())


def test_the_host_keeps_a_choice_in_the_family(tmp_path: Path) -> None:
    from batten.governed.databricks import DatabricksSql
    from batten.hosting.databricks._stores import with_settings
    from batten.postgres.permissions import LedgerKeys
    from batten.postgres.settings import PostgresSettings

    sql = DatabricksSql(
        lambda _token: None,
        "wh-1",
        lambda _name, _value: None,
        offered=("wh-1", "wh-2"),
    )
    listed_dir = tmp_path / "listed"
    listed_dir.mkdir()
    listed = deploy(listed_dir, declared(components=["permissions", "settings"]))
    assert [c.name for c in components_of(listed)] == ["permissions", "settings"]
    given = with_ledger(
        DatabricksBindings(governed=sql), family(), LedgerKeys(b"k" * 32)
    )
    assert given is not None and given.host_ledger
    built = with_settings(given, listed, family())
    assert built is not None and built.host_ledger
    assert built.governed is not sql
    assert isinstance(getattr(built.governed, "choices", None), PostgresSettings)


def test_without_the_settings_store_one_warehouse_is_unchanged(tmp_path: Path) -> None:
    from batten.governed.databricks import DatabricksSql
    from batten.hosting.databricks._stores import with_settings

    one = DatabricksSql(lambda _token: None, "wh-1", lambda _name, _value: None)
    none_dir = tmp_path / "none"
    none_dir.mkdir()
    deployment = deploy(none_dir, CAPABILITIES)
    assert deployment.stores is None
    kept = with_settings(DatabricksBindings(governed=one), deployment, None)
    assert kept is not None and kept.governed is one
    assert getattr(kept.governed, "choices", None) is None
    assert getattr(kept.governed, "offered", ()) == ("wh-1",)


def test_one_warehouse_does_not_attach_settings_when_listed(tmp_path: Path) -> None:
    from batten.governed.databricks import DatabricksSql
    from batten.hosting.databricks._stores import with_settings

    one = DatabricksSql(lambda _token: None, "wh-1", lambda _name, _value: None)
    listed = tmp_path / "one-listed"
    listed.mkdir()
    deployment = deploy(listed, declared(components=["permissions", "settings"]))
    kept = with_settings(DatabricksBindings(governed=one), deployment, family())
    assert kept is not None and kept.governed is one
    assert getattr(kept.governed, "choices", None) is None


def test_a_model_budget_is_counted_in_the_store_when_the_binding_lists_model(
    tmp_path: Path,
) -> None:
    aliases = {
        "chat": AliasBinding("m", Echo(), Budget(1000)),
    }
    given = DatabricksBindings(model=ModelBindingConfig(aliases))
    assert given.model is not None
    release = deploy(tmp_path, declared(components=["permissions", "model"]))
    kept = model_binding(release, given, family())
    assert kept is not None and kept.aliases == aliases
    assert isinstance(kept.spend, PostgresSpend)
    other = tmp_path / "other"
    other.mkdir()
    assert model_binding(deploy(other, declared()), given, family()) is given.model
    assert model_binding(release, given, None) is given.model
    assert model_binding(release, DatabricksBindings(), family()) is None
