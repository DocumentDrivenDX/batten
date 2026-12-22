"""Notification channels and multi-instance realtime on the deployed Databricks host.

The stores binding carries the operator settings (`notify`, `realtime` audiences) and the
host builds the send ledger and the relay from its own connection source. Fakes here; the
PostgreSQL cases are marked `integration`. Nothing ran against a Databricks workspace."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path

import pytest
from batten.capabilities import EgressBinding, RealtimeBindingConfig, SecretsBinding
from batten.contracts import Actor
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    check_bindings,
    notifications,
    with_ledger,
    with_realtime,
)
from batten.hosting.databricks._stores import components_of
from batten.network.egress import RawResponse
from batten.notify import Notifications, create_notify, parse_channels
from batten.notify.memory import MemoryDirectory
from batten.postgres import ConnectionSource, SourceSettings, StoreFamily
from batten.postgres.notify import PostgresSendLedger
from batten.postgres.permissions import LedgerKeys
from batten.realtime import AudienceAccess, Broker
from batten.realtime import parse_channels as parse_realtime
from pgsupport import SCHEMA
from test_databricks_capabilities import DurableStore, deploy

BACKEND = {
    "kind": "https",
    "host": "api.mail.example.test",
    "target": "/v1/send",
    "request": {"To": "$to", "Subject": "$subject", "TextBody": "$body"},
    "sender": "noreply@example.test",
    "credential": {"secret": "mail-key"},
}
NOTIFY = {
    "channels": {
        "mail": {
            "backend": BACKEND,
            "templates": {"welcome": {"subject": "Hi $name", "body": "Hello $name"}},
        }
    }
}
CHANNELS = [{"id": "mail", "kind": "email", "templates": ["welcome"]}]
REALTIME = {"channels": [{"id": "invoices", "payload": "invoice-event"}]}
PERSON = "user:person@example.org"


def stores(**extra: object) -> dict[str, object]:
    return {
        "schema": "batten_store",
        "components": ["permissions", "notify", "realtime"],
        "sharesApplicationData": True,
        **extra,
    }


def declared(**extra: object) -> dict[str, object]:
    return {
        "hooks": ["submit"],
        "channels": CHANNELS,
        "realtime": REALTIME,
        "stores": stores(**{
            "notify": NOTIFY,
            "realtime": {"audiences": {"invoices": "everyone"}},
            **extra,
        }),
    }


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


class Secrets:
    async def read(self, key: str) -> str | None:
        return "fabricated-secret" if key == "mail-key" else None


class Transport:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def send(
        self,
        *,
        host: str,
        method: str,
        target: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout_ms: int,
        max_bytes: int,
    ) -> RawResponse:
        self.calls.append((host, target))
        return RawResponse(200, {}, b"{}")


def operator(transport: Transport | None = None) -> DatabricksBindings:
    return DatabricksBindings(
        secrets=SecretsBinding({}, Secrets()),
        egress=EgressBinding(transport or Transport()),
    )


def family() -> StoreFamily:
    return StoreFamily(ConnectionSource(SourceSettings("host=unused")), "example.app")


def test_the_stores_binding_carries_notify_and_realtime_settings(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, declared())
    plan = deployment.stores
    assert plan is not None and plan.notify == NOTIFY
    assert plan.audiences == {"invoices": "everyone"}
    assert [c.name for c in components_of(deployment)] == [
        "permissions",
        "notify",
        "realtime",
    ]


def test_audiences_may_name_subjects(tmp_path: Path) -> None:
    deployment = deploy(
        tmp_path, declared(realtime={"audiences": {"invoices": [PERSON]}})
    )
    assert deployment.stores is not None
    assert deployment.stores.audiences == {"invoices": frozenset({PERSON})}


@pytest.mark.parametrize(
    "changes",
    [
        {"notify": "x"},
        {"realtime": {"audiences": {"invoices": "anyone"}}},
        {"realtime": {"audiences": {"invoices": [1]}}},
        {"realtime": {"audiences": {"invoices": "everyone"}, "extra": 1}},
        {"realtime": ["invoices"]},
        {"components": ["permissions", "realtime"]},  # notify settings need `notify`
        {"components": ["permissions", "notify"]},  # realtime settings need `realtime`
    ],
)
def test_a_malformed_notify_or_realtime_setting_is_refused(
    tmp_path: Path, changes: dict[str, object]
) -> None:
    with pytest.raises(ValueError):
        deploy(tmp_path, declared(**changes))


def test_declared_channels_need_the_notify_setting(tmp_path: Path) -> None:
    settings = declared()
    stores_settings = {k: v for k, v in stores().items() if k != "notify"}
    with pytest.raises(ValueError, match="notify setting"):
        deploy(tmp_path, {**settings, "stores": stores_settings})


async def test_channels_are_built_over_the_postgres_send_ledger(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, declared())
    binding = await notifications(deployment, operator(), family())
    assert binding is not None and set(binding.channels) == {"mail"}
    assert isinstance(binding.ledger, PostgresSendLedger)
    assert await binding.directory.address(PERSON, "email") == "person@example.org"


async def test_notifications_need_the_family_secrets_and_egress(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, declared())
    with pytest.raises(ValueError, match="notify setting"):
        await notifications(deployment, operator(), None)
    with pytest.raises(ValueError, match="secrets and egress"):
        await notifications(deployment, DatabricksBindings(), family())
    gone = {**BACKEND, "credential": {"secret": "gone"}}
    channel = {"backend": gone, "templates": NOTIFY["channels"]["mail"]["templates"]}
    other = tmp_path / "other"
    other.mkdir()
    changed = deploy(other, declared(notify={"channels": {"mail": channel}}))
    with pytest.raises(ValueError, match="secret that cannot be read"):
        await notifications(changed, operator(), family())


def test_a_release_without_channels_builds_no_notification_binding(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, {"hooks": ["submit"], "stores": stores()})
    assert asyncio.run(notifications(deployment, operator(), family())) is None


def test_the_host_builds_a_broker_with_a_relay_from_the_audiences(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, declared())
    built = with_realtime(operator(), deployment, family(), deployment.identities)
    assert built is not None and built.realtime is not None
    assert built.realtime.broker.has_relay


def test_the_broker_the_host_built_is_not_a_second_broker(tmp_path: Path) -> None:
    """Found by running the host on a Databricks App: the composed bindings carry the host's
    own broker into `check_bindings`, which must not count it against the operator's."""
    deployment = deploy(
        tmp_path,
        {
            "realtime": REALTIME,
            "stores": stores(realtime={"audiences": {"invoices": "everyone"}}),
        },
    )
    made = family()
    built = with_realtime(
        with_ledger(DatabricksBindings(), made, LedgerKeys(b"k" * 32)),
        deployment,
        made,
        deployment.identities,
    )
    assert built is not None and built.host_realtime
    check_bindings(deployment, built)


def test_an_operator_broker_is_never_replaced_by_the_host_one(tmp_path: Path) -> None:
    deployment = deploy(
        tmp_path,
        {
            "realtime": REALTIME,
            "stores": stores(realtime={"audiences": {"invoices": "everyone"}}),
        },
    )
    given = DatabricksBindings(
        DurableStore(),
        realtime=RealtimeBindingConfig(
            Broker(AudienceAccess({"invoices": "everyone"}, lambda _s: True))
        ),
    )
    kept = with_realtime(given, deployment, family(), deployment.identities)
    assert kept is given and not kept.host_realtime


def test_without_audiences_the_operator_broker_stands(tmp_path: Path) -> None:
    plain = deploy(
        tmp_path,
        {"hooks": ["submit"], "realtime": REALTIME, "stores": stores(notify=NOTIFY)},
    )
    given = DatabricksBindings(
        DurableStore(),
        realtime=RealtimeBindingConfig(
            Broker(AudienceAccess({"invoices": "everyone"}, lambda _s: True))
        ),
    )
    assert with_realtime(given, plain, family(), plain.identities) is given


def test_two_realtime_brokers_are_refused(tmp_path: Path) -> None:
    deployment = deploy(tmp_path, declared())
    both = DatabricksBindings(
        realtime=RealtimeBindingConfig(
            Broker(AudienceAccess({"invoices": "everyone"}, lambda _s: True))
        ),
    )
    with pytest.raises(ValueError, match="two realtime brokers"):
        check_bindings(deployment, both)


@pytest.mark.integration
async def test_two_hosts_on_one_database_send_one_notification(
    tmp_path: Path, store_database: str
) -> None:
    """Two instances of one deployment, each with its own connection source and the ledger the
    host builds from it, deliver one message for one key."""
    deployment = deploy(tmp_path, declared())
    transport = Transport()
    sources = [
        ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
        for _ in range(2)
    ]
    try:
        hosts: list[Notifications] = []
        for source in sources:
            binding = await notifications(
                deployment, operator(transport), StoreFamily(source, "example.app")
            )
            assert binding is not None
            hosts.append(
                create_notify(
                    parse_channels(CHANNELS),
                    binding.channels,
                    MemoryDirectory({(PERSON, "email"): "person@example.org"}),
                    binding.ledger,
                    Actor(PERSON),
                )
            )

        async def send(index: int):
            try:
                return (
                    await hosts[index % 2]
                    .channel("mail")
                    .send(PERSON, "welcome", {"name": "Pat"}, key="welcome-1")
                )
            except Exception as error:
                return error

        results = await asyncio.gather(*(send(n) for n in range(6)))
        await asyncio.sleep(0)
        again = await send(0)
        assert len(transport.calls) == 1
        assert not isinstance(again, Exception) and again.status == "accepted"
        assert all(
            isinstance(r, Exception) and getattr(r, "detail", "") == "in_flight"
            for r in results
            if isinstance(r, Exception)
        )
    finally:
        for source in sources:
            await source.aclose()


@pytest.mark.integration
async def test_two_hosts_on_one_database_share_a_realtime_message(
    tmp_path: Path, store_database: str
) -> None:
    """A viewer on one instance receives what the other instance published, through the
    relay the host builds from the stores binding; the publisher's viewer gets it once."""
    deployment = deploy(tmp_path, declared())
    sources = [
        ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
        for _ in range(2)
    ]
    brokers: list[Broker] = []
    try:
        for source in sources:
            built = with_realtime(
                operator(),
                deployment,
                StoreFamily(source, "example.app"),
                deployment.identities,
            )
            assert built is not None and built.realtime is not None
            broker = built.realtime.broker
            broker.admit(parse_realtime(REALTIME["channels"]))
            brokers.append(broker)
        own = await brokers[0].subscribe("invoices", PERSON)
        remote = await brokers[1].subscribe("invoices", PERSON)
        await asyncio.sleep(0.3)  # both relays have started watching
        spec = brokers[0].spec("invoices")
        sent = await brokers[0].send(spec, {"n": 1}, None)
        assert sent.local == 1 and sent.relayed
        message = await remote.receive(3)
        assert message is not None and message.value == {"n": 1}
        assert (await own.receive(0.1)) is not None
        assert await own.receive(0.6) is None and await remote.receive(0.6) is None
    finally:
        for broker in brokers:
            await broker.aclose()
        for source in sources:
            await source.aclose()
